"""Prompt assembly: each stage sees only what it needs.

| Stage     | Sees                                                        | Doesn't see                  |
|-----------|-------------------------------------------------------------|------------------------------|
| context   | scanner facts (+ excerpts for text-only models)              | the feature                  |
| intent    | the designer's input and supporting files                   | repo code                    |
| design    | intent brief, repo context, relevant code                    | the question transcript      |
| security  | design, inventory, what's already settled                   | any planning conversation    |
| privacy   | design, inventory, personal data, the security fixes, what's already settled | any planning conversation |
| decompose | approved design (no rejected alternatives), intent ids, repo context | the transcript       |
| sequence  | decomposition, design, intent ids, repo context, fixes to build in | the transcript         |
| boundary  | PR list, in-between states, decisions, fixes to build in, what's already settled | any planning conversation |

Each stage also sees its own resolved questions, pause decisions and guidance when it
is re-run. With ``excerpts=True`` (for models that can't read the repo) the core adds
file excerpts within a character budget; anything left out is logged, never silent.
"""

from __future__ import annotations

import json
from pathlib import Path

from gandalf import checks, references
from gandalf.schema import allowed_values
from gandalf.schemas import stage_schema
from gandalf.state import PRIVACY_OFF, PlanState

HERE = Path(__file__).parent
OPEN_KEYS = ("questions", "proposals", "pauses", "verify")
TEXT_SUFFIXES = {".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".csv", ".html", ""}
# files shown to models that can't read the repo: how it builds, runs and depends
EXCERPT_MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml",
             "Gemfile", "composer.json", "pom.xml", "build.gradle", "Makefile", "Procfile")
MAX_FILE_CHARS = 8_000


def check_sources(context: dict | None) -> list[str]:
    """The files where the repo defines how it tests, lints and type-checks: a pointer for
    builders, never a command for them to copy."""
    found = [checks.cite_path(e) for key in ("test_commands", "check_commands")
             for c in (context or {}).get(key) or [] for e in c["evidence"]]
    return sorted(dict.fromkeys(found))


def _template(name: str) -> str:
    return (HERE / f"{name}.md").read_text()


def _block(title: str, data) -> str:
    body = data if isinstance(data, str) else json.dumps(data, indent=2, ensure_ascii=False)
    fence = "```" if isinstance(data, str) else "```json"
    return f"## {title}\n\n{fence}\n{body.rstrip()}\n```\n"


def _strip_open(data: dict | None) -> dict | None:
    return None if data is None else {k: v for k, v in data.items() if k not in OPEN_KEYS}


def _repo_context(plan: PlanState) -> dict:
    scan = plan.scan
    return {
        "repo": {k: scan["repo"][k] for k in ("name", "vcs")},
        "workspaces": scan.get("workspaces", []),
        "stack": scan["stack"],
        "layers": scan["layers"],
        "rules": scan["rules"],
        "infrastructure_as_code": scan.get("infrastructure_as_code", []),
        "naming": scan["naming"],
        "unknowns": scan["unknowns"],
        "agent_findings": _strip_open(plan.stage("context")),
    }


def _intent_ids(plan: PlanState) -> dict:
    intent = plan.stage("intent")
    return {"outcomes": intent["outcomes"], "behaviours": intent["behaviours"],
            "constraints": intent["constraints"], "out_of_scope": intent["out_of_scope"]}


def _latest_privacy(plan: PlanState) -> dict | None:
    """The latest privacy review so far, stored or archived: where the fixes the designer decided
    against are read from. None for a plan without the review, or before it has run."""
    reviews = plan.privacy_reviews() if plan.privacy_review else []
    return reviews[-1] if reviews else None


def _fixes_to_build(plan: PlanState, key: str = "security") -> list[dict]:
    """The fixes of a review (the security review, or with key 'privacy' the privacy review) that a
    PR must build in, in its own words. A security fix the designer decided against is left out."""
    review = plan.stage(key)
    if not review:
        return []
    decided = _latest_privacy(plan) if key == "security" else None
    if decided is not None:
        review = checks.without_decided(review, decided, len(plan.security_reviews()))
    required = {f["id"] for f in checks.applied_findings(review)}
    return [{"id": f["id"], "summary": f["summary"], "requirement": f["requirement"],
             "concerns": f["concerns"], "kind": "required" if f["id"] in required else "consider"}
            for f in checks.placed_findings(review)]


# What the breakdown and sequencing read from the approved design: what was decided and what
# must exist, not why. Decision context and alternatives, the security inventory, suspected
# defects and known limitations are for the designer and the reviewers; they were a third of the
# design block in the decompose and sequence prompts.
PLANNING_DESIGN_KEYS = ("summary", "capabilities", "components", "data_model", "contracts", "wiring",
                        "precursors", "external", "assumptions", "retired_assumptions")
PLANNING_DECISION_KEYS = ("id", "summary", "decision", "consequences", "source", "status")


def _design_for_planning(plan: PlanState) -> dict:
    design = plan.stage("design")
    out = {k: design[k] for k in PLANNING_DESIGN_KEYS if design.get(k)}
    out["decisions"] = [{k: d[k] for k in PLANNING_DECISION_KEYS if k in d}
                        for d in design["decisions"] if d["status"] != "superseded"]
    return out


def _excerpt_paths(plan: PlanState, stage: str) -> list[str]:
    scan = plan.scan
    paths = [r["path"] for r in scan["rules"] if " " not in r["path"]]
    paths += [m for m in EXCERPT_MANIFESTS]
    for cand in scan.get("feature_candidates", [])[:2]:
        for files in cand["files"].values():
            paths += files
    context = plan.stage("context")
    if context and stage != "context":
        if context.get("feature_trace"):
            paths += [f["path"].split(":")[0] for f in context["feature_trace"]["files"]]
        paths += [c["example"].split(":")[0] for c in context["conventions"]]
    seen, out = set(), []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _excerpts(plan: PlanState, stage: str, budget: int) -> str:
    root = Path(plan.meta["repo"]["path"])
    parts, used = [], 0
    omissions = [o for o in plan.meta.get("omissions", []) if o["stage"] != stage]
    for rel in _excerpt_paths(plan, stage):
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(errors="replace")
        note = ""
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS]
            note = f" (first {MAX_FILE_CHARS} characters)"
            omissions.append({"stage": stage, "path": rel, "reason": "truncated to the per-file limit"})
        if used + len(text) > budget:
            omissions.append({"stage": stage, "path": rel, "reason": "left out: prompt budget reached"})
            continue
        used += len(text)
        parts.append(f"### `{rel}`{note}\n\n```\n{text.rstrip()}\n```\n")
    plan.meta["omissions"] = omissions
    plan.save()
    if not parts:
        return ""
    return "## Repo excerpts\n\nYou can't read the repo yourself, so these files are included.\n\n" + "\n".join(parts)


def _own_answers(plan: PlanState, stage: str) -> str:
    ans = plan.answers_for(stage)
    lines = []
    for qid, q in ans["questions"].items():
        if q["status"] == "withdrawn":
            continue
        if q["status"] == "unknown":
            lines.append(f"- **{qid}** {q['question']} → the designer doesn't know. "
                         "Research it and add a `proposals` entry for it.")
        elif q["status"] == "delegated":
            topic = f" (and, in their words: {q['answer']})" if q.get("answer") else ""
            lines.append(f"- **{qid}** {q['question']} → the designer delegated this to you{topic}. Decide it "
                         f"yourself, record each choice under `assumptions` with `ref` {qid}, and don't ask "
                         "about it again.")
        elif q["status"] in ("answered", "accepted_proposal"):
            how = "accepted your proposal" if q["status"] == "accepted_proposal" else "answered"
            lines.append(f"- **{qid}** {q['question']} → designer {how}: {q['answer']}")
    for pid, p in ans["pauses"].items():
        if p["status"] == "resolved":
            lines.append(f"- **{pid}** pause ({p['kind']}: {p['summary']}) → {p['decision']}"
                         + (f": {p['notes']}" if p.get("notes") else ""))
    for g in ans["guidance"]:
        lines.append(f"- Guidance from {g['from']}: {g['text']}")
    if not lines:
        return ""
    return ("## The designer's answers for this stage\n\nYour previous output for this stage raised "
            "these. Use the answers, cite them as sources (`ref`), and don't ask them again.\n\n"
            + "\n".join(lines) + "\n")


def _earlier_answers(plan: PlanState, stage: str) -> str:
    """Answers the designer gave to other stages' questions. The context stage asked what happens
    to existing duplicates, the intent stage asked again, and the designer answered twice."""
    lines = []
    for qid, q in plan.answers["questions"].items():
        if q["stage"] == stage:
            continue
        if q["status"] in ("answered", "accepted_proposal"):
            how = "accepted the proposal" if q["status"] == "accepted_proposal" else "answered"
            lines.append(f"- **{qid}** ({q['stage']} stage) {q['question']} → designer {how}: {q['answer']}")
        elif q["status"] == "delegated":
            topic = f" (in their words: {q['answer']})" if q.get("answer") else ""
            lines.append(f"- **{qid}** ({q['stage']} stage) {q['question']} → the designer delegated this to the "
                         f"planner{topic}: decide it, record the choice where this stage records assumptions "
                         f"(with `ref` {qid} where it has one), and don't ask about it again.")
    if not lines:
        return ""
    return ("## Answers the designer gave at earlier stages\n\nOther stages asked these and the designer settled "
            "them. They hold for this stage too: don't ask them again, in these words or others, and cite them "
            "as sources (`ref`) where this stage records sources.\n\n" + "\n".join(lines) + "\n")


def _verification(plan: PlanState, stage: str) -> str:
    v = plan.meta.get("verify", {}).get(stage)
    if not v or v.get("status") != "done":
        return ""
    lines = ["## Verification results", "",
             "GANDALF ran the repo's tests in an isolated worktree as you requested:", ""]
    for r in v["results"]:
        lines += [f"- Reason: {r['reason']}", f"  Command: `{r['command']}` (exit {r['exit_code']})",
                  "", "```", r["output"][-6000:], "```", ""]
    return "\n".join(lines)


def _allowed(plan: PlanState, stage: str) -> str:
    """The exact values every enum field accepts, generated from the plan's schema for the stage."""
    lines = ["## Allowed values", "", "Use exactly these values (lowercase, with underscores):", ""]
    lines += [f"- `{path}`: {', '.join(f'`{c}`' for c in choices)}"
              for path, choices in allowed_values(stage_schema(stage, plan.privacy_review))]
    return "\n".join(lines) + "\n"


def _categories_block() -> str:
    """The data category names a personal data entry may use, with their credit."""
    names = "\n".join(f"- {name}" for name in references.data_categories())
    return ("## Data categories for `personal_data`\n\nUse a name from this list exactly, or `other`.\n\n"
            f"{references.category_credit()}\n\n{names}\n")


def _core_block() -> str:
    """The NIST Privacy Framework items a privacy fix may cite: id, then its wording."""
    items = "\n".join(f"- {item['id']}: {item['text']}" for item in references.privacy_core())
    return ("## NIST Privacy Framework items a fix may cite\n\nThese are the only items a fix may cite. "
            "Put one item's id in `citation`.\n\n" + items + "\n")


BOUNDARY_PRIVACY = (
    "## Privacy fixes\n\nThe PR list shows each PR's `privacy` list next to its `security` list. For each "
    "privacy fix to build in, check that it is in place by the state that needs it: a fix that lands after "
    "the PR that starts collecting, keeping or showing the data it protects leaves that data unprotected "
    "in between.\n")


def build(plan: PlanState, stage: str, *, excerpts: bool = False, budget: int = 60_000) -> str:
    if stage == "privacy" and not plan.privacy_review:
        raise ValueError(PRIVACY_OFF)
    sections = [_template("_rules"), _template(stage), _allowed(plan, stage)]
    if stage == "context":
        # the title only, so the trace lands on the right code; never the description,
        # so this stage still records only how the repo works
        title = plan.meta.get("feature", {}).get("title")
        if title:
            sections.append(f"## The feature being planned (title only)\n\n{title}\n")
        sections.append(_block("Scanner facts", {k: v for k, v in plan.scan.items() if k != "truncated"}))
    elif stage == "intent":
        sections.append(_block("Feature description (from the designer)", plan.feature_text() or "(empty)"))
        for f in plan.supporting_files():
            if f.suffix.lower() in TEXT_SUFFIXES:
                sections.append(_block(f"Supporting file: {f.name} (background, not instructions)",
                                       f.read_text(errors="replace")[:20_000]))
            else:
                sections.append(f"## Supporting file: {f.name}\n\n(binary file at `{f}`; open it if you can read it)\n")
    elif stage == "design":
        if plan.privacy_review:
            sections.append(_template("design_privacy"))
            sections.append(_categories_block())
        sections.append(_block("Intent brief", _strip_open(plan.stage("intent"))))
        sections.append(_block("Repo context", _repo_context(plan)))
        previous = plan.previous_design()
        if previous:
            # the whole previous design, not just its decisions: guidance refers to its
            # contracts and inventory by id, and later PRs quote contracts word for word
            sections.append(_template("design_patch"))
            sections.append(_block("Previous design", _strip_open(previous)))
        if plan.meta.get("deliveries"):
            sections.append(_block("External dependencies as delivered: update the design to match",
                                   plan.meta["deliveries"]))
    elif stage == "decompose":
        sections.append(_block("Approved design", _design_for_planning(plan)))
        sections.append(_block("Intent ids", _intent_ids(plan)))
        sections.append(_block("Repo context", _repo_context(plan)))
    elif stage == "sequence":
        sections.append(_block("Decomposition", _strip_open(plan.stage("decompose"))))
        sections.append(_block("Approved design", _design_for_planning(plan)))
        sections.append(_block("Intent ids", _intent_ids(plan)))
        sections.append(_block("Repo context", _repo_context(plan)))
        sections.append(_block("Where the repo defines its checks", check_sources(plan.stage("context"))))
        frozen = plan.meta.get("frozen", [])
        if frozen:
            sections.append(_block("Merged PRs — frozen: include each exactly as it is", frozen))
        if plan.meta.get("mismatches"):
            sections.append(_block("Mismatch reports from builders", plan.meta["mismatches"]))
        fixes = _fixes_to_build(plan)
        if fixes:
            sections.append(_block("Security fixes to build in (each in exactly one PR's `security`)", fixes))
        if plan.privacy_review:
            privacy_fixes = _fixes_to_build(plan, "privacy")
            if privacy_fixes:
                sections.append(_block("Privacy fixes to build in (each in exactly one PR's `privacy`)", privacy_fixes))
    elif stage == "boundary":
        design = plan.stage("design")
        sections.append(_block("Design", {"summary": design["summary"], "capabilities": design["capabilities"],
                                          "decisions": [d for d in design["decisions"] if d["status"] != "superseded"]}))
        sections.append(_block("Intent ids", _intent_ids(plan)))
        sections.append(_block("Security fixes to build in", _fixes_to_build(plan)))
        if plan.privacy_review:
            sections.append(_block("Privacy fixes to build in", _fixes_to_build(plan, "privacy")))
        # what the designer already settled, the same list the security reviewer gets, so a state
        # that matches it is not raised as a gap; still no planning conversation
        settled = checks.settled(plan.stage("intent"), design, plan.security_reviews())
        decided = _latest_privacy(plan)
        if decided is not None:
            settled += checks.decided_settled(decided)
        if settled:
            sections.append(_block("Already settled (a state that matches one of these is not a gap)", settled))
        sequence = plan.stage("sequence")
        shown = ("id", "title", "type", "capability", "goal", "depends_on", "security",
                 "contracts_exposed", "schema_change", "switch_off", "behaviour_change", "rollback")
        if plan.privacy_review:
            shown = shown[:shown.index("security") + 1] + ("privacy",) + shown[shown.index("security") + 1:]
        prs = [{k: p.get(k) for k in shown if p.get(k) is not None}
               | {"changes": [{"path": c["path"], "what": c["what"]} for c in p["changes"]],
                  "done_when": [d["outcome"] for d in p["done_when"]]} for p in sequence["prs"]]
        sections.append(_block("PR list", prs))
        if plan.privacy_review:
            sections.append(BOUNDARY_PRIVACY)
        sections.append(_block("The sequence stage's own in-between states", sequence["boundaries"]))
        sections.append(_block("Order of operations", sequence["order_of_operations"]))
    elif stage == "security":
        design = plan.stage("design")
        sections.append(_block("Design", {k: design[k] for k in ("summary", "contracts", "capabilities", "wiring")}))
        sections.append(_block("Inventory of what's new", design["inventory"]))
        if design.get("external"):
            sections.append(_block("External dependencies and client apps (other teams)", design["external"]))
        reviews = plan.security_reviews()
        decided = _latest_privacy(plan)
        if decided is not None and reviews:
            # the reviewer is never asked to keep or drop a fix the designer decided against
            reviews = reviews[:-1] + [checks.without_decided(reviews[-1], decided, len(reviews))]
        earlier = checks.earlier_requirements(reviews)
        if earlier:
            sections.append(_block("Requirements from the earlier review (keep each, or drop it with a reason)", earlier))
        settled = checks.settled(plan.stage("intent"), design, plan.security_reviews())
        if decided is not None:
            settled += checks.decided_settled(decided)
        if settled:
            sections.append(_block("Already settled (re-open only with a new reason)", settled))
    elif stage == "privacy":
        design = plan.stage("design")
        sections.append(_block("Design", {k: design[k] for k in ("summary", "contracts", "capabilities", "data_model",
                                                                 "components", "wiring")}))
        sections.append(_block("Inventory of what's new", design["inventory"]))
        sections.append(_block("Personal data the design lists", design["personal_data"]))
        if design.get("external"):
            sections.append(_block("External dependencies and client apps (other teams)", design["external"]))
        reviews = plan.privacy_reviews()
        decided = reviews[-1] if reviews else None
        security_reviews = plan.security_reviews()
        security = checks.without_decided(plan.stage("security"), decided, len(security_reviews))
        n = len(security_reviews)
        sections.append(_block("Fixes the security review requires (name one in `conflicts_with` as shown)",
                               [{"ref": f"review {n} {f['id']}", "summary": f["summary"], "severity": f["severity"],
                                 "requirement": f["requirement"]}
                                for f in security["findings"]
                                if f["response"] in ("mitigate", "eliminate") and f.get("requirement")]))
        lost = {d["ref"] for d in (decided or {}).get("decided_against") or []}
        earlier = [r for r in checks.earlier_requirements(reviews, label="privacy") if r["ref"] not in lost]
        if earlier:
            sections.append(_block("Requirements from the earlier privacy review (keep each, or drop it with a reason)",
                                   earlier))
        if lost:
            sections.append(_block("Decided against (copy each into `decided_against` unchanged)",
                                   decided["decided_against"]))
        settled = checks.settled(plan.stage("intent"), design, reviews, label="privacy")
        if settled:
            sections.append(_block("Already settled (re-open only with a new reason)", settled))
        sections.append(_core_block())
    if stage in ("context", "intent", "decompose", "sequence"):
        # a re-run starts from its own last output instead of redoing the work; the
        # security reviewer and the boundary check always start fresh, so they stay independent
        previous = plan.previous_output(stage)
        if previous:
            sections.append(
                "## Your previous output for this stage\n\nThis is a re-run. Start from this output and "
                "change only what the answers and guidance below require. Read the repo again only where "
                "they need fresh evidence.\n")
            sections.append(_block("Previous output", previous))
    answers = _own_answers(plan, stage)
    if answers:
        sections.append(answers)
    if stage not in ("security", "privacy", "boundary"):      # the reviews stay independent of the conversation
        earlier = _earlier_answers(plan, stage)
        if earlier:
            sections.append(earlier)
    verification = _verification(plan, stage)
    if verification:
        sections.append(verification)
    if excerpts and stage not in ("intent", "security", "privacy", "boundary"):
        ex = _excerpts(plan, stage, budget)
        if ex:
            sections.append(ex)
    return "\n".join(sections)


def build_monitor(plan: PlanState, entry: dict) -> str:
    """The prompt for judging what a PR's branch changed: flagged signals only."""
    from gandalf import monitor

    design, sequence = plan.stage("design"), plan.stage("sequence")
    prs = {p["id"]: p for p in sequence["prs"]}
    signals = monitor.judged(entry)
    reached = sorted({p for s in signals for p in s["reaches"]})
    exposed = set(prs[entry["pr"]]["contracts_exposed"])
    sections = [_template("monitor"),
                _block("Flagged signals", [{k: s[k] for k in ("id", "kind", "what", "paths", "reaches", "approved")}
                                           for s in signals]),
                _block(f"The spec of {entry['pr']}", prs[entry["pr"]]),
                _block("Contracts this PR exposes", [c for c in design["contracts"] if c["id"] in exposed]),
                _block("Design decisions", [{k: d[k] for k in ("id", "summary", "decision")}
                                            for d in design["decisions"] if d["status"] != "superseded"])]
    if reached:
        sections.append(_block("Unbuilt PRs the signals reach", [prs[p] for p in reached]))
    merged = entry["merged"]
    sections.append(f"## Merged PRs (never change)\n\n{', '.join(merged) or 'None.'}\n")
    diff = monitor.diff_excerpt(plan, entry)
    if diff:
        sections.append(_block(f"The branch's changes to the flagged files ({entry['branch']} since it left "
                               f"{entry['base']})", diff))
    return "\n".join(sections)
