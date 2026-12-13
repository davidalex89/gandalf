"""Which model runs each stage.

Each stage names a tier (``strong``, ``standard``, ``fast``) or a model directly, and each
tier names a model. Model names change every few months; what a stage needs doesn't, so a
new model is a one-line change to a tier. Four layers, each overriding the one before:

1. built-in defaults (below)
2. the user's file, ``<plans home>/config.toml`` (``$GANDALF_CONFIG`` points elsewhere)
3. the copy saved with a plan when it was scanned, changed later with ``gandalf models --set``
4. ``--model STAGE=VALUE`` and ``--tier TIER=MODEL`` on ``scan`` and ``run``

A plan keeps the settings it was scanned with, so a plan resumed next week runs on the same
models even if the user's file changed. The core never calls a model: the plugin's skill
starts each stage's subagent on the model named here, and ``gandalf run`` puts it into
``model_cmd`` wherever the command says ``{model}``.

Escalation: after ``escalate_after`` rejections of a stage since it was last
accepted, its next attempt runs one tier up (fast to standard, standard to strong), and again
after as many more. A stage that names a model directly stays on it. This is what makes a
cheap model a safe default for the structured stages: a wrong shape costs a retry, and a
stage that keeps failing moves to a model that can do it.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from gandalf.repo import plans_home

STAGES = ("context", "intent", "design", "security", "privacy", "decompose", "sequence", "boundary", "monitor")
TIERS = ("strong", "standard", "fast")
NEXT_TIER = {"fast": "standard", "standard": "strong"}
DEFAULT_ESCALATE_AFTER = 2

# Defaults from measured runs. Every real catch came from the design,
# security and boundary stages, and the security and boundary stages on Sonnet missed findings
# the strong tier caught, so they stay strong. Sequence on Haiku was tested on two
# repositories: each sequence needed one retry, as Sonnet's did, and the boundary check
# found no more in them than in Sonnet's, so it is fast. Context was fast at first: on Haiku it
# found a real defect Sonnet's missed, then on a later repository its trace never reached the
# table the feature was about. No check can reject a miss like that, so context is standard.
# Intent and decompose have no fast-tier evidence yet and stay standard. Escalation
# covers a fast stage that keeps failing.
DEFAULT_TIERS = {"strong": "opus", "standard": "sonnet", "fast": "haiku"}
DEFAULT_STAGES = {"context": "standard", "intent": "standard", "design": "strong", "security": "strong",
                  "decompose": "standard", "sequence": "fast", "boundary": "strong", "monitor": "standard"}
# The privacy review is optional, so its default sits apart from DEFAULT_STAGES: a plan without
# the review carries no privacy model.
DEFAULT_PRIVACY_STAGE = "strong"
DEFAULT_PRIVACY_REVIEW = False

TEMPLATE = """\
# GANDALF settings: which model runs each planning stage.
# A stage names a tier (strong, standard, fast) or a model directly.
# Settings are copied into a plan when it's scanned; change a plan later with
#   gandalf models --out <plan folder> --set design=sonnet

[tiers]
strong = "opus"
standard = "sonnet"
fast = "haiku"

[stages]
context = "standard"
intent = "standard"
design = "strong"
security = "strong"
decompose = "standard"
sequence = "fast"
boundary = "strong"
monitor = "standard"
# The privacy review is optional: only plans that have it use this line.
privacy = "strong"

[review]
# The default for new plans: true gives each new plan the privacy review. A plan keeps the
# choice it was created with. `gandalf scan --privacy-review` or `--no-privacy-review`
# overrides this for one new plan.
privacy = false

[retry]
# After this many rejections in a row, a stage's next attempt runs one tier up
# (fast to standard, standard to strong). 0 turns it off.
escalate_after = 2

[run]
# For `gandalf run` and `gandalf monitor check`: a command that reads a prompt on stdin and
# prints JSON. {model} becomes each stage's model.
# model_cmd = "claude -p --model {model}"
"""


# Written by ``gandalf config --decline``, so the assistant doesn't offer a settings file again.
DECLINED_NOTE = "settings-offer-declined.txt"
DECLINED_TEXT = (
    "You told GANDALF you don't want a settings file, so the assistant won't offer to write one again.\n"
    "Delete this file and it will offer again. `gandalf config --init` writes a settings file whenever you want one.\n")


class SettingsError(ValueError):
    pass


def config_path() -> Path:
    env = os.environ.get("GANDALF_CONFIG")
    return Path(env).expanduser() if env else plans_home() / "config.toml"


def declined_path() -> Path:
    """The note that the designer said no to a settings file, in the plans folder."""
    return plans_home() / DECLINED_NOTE


def offer_declined() -> bool:
    """Whether the note exists; deleting it brings the offer back."""
    return declined_path().is_file()


def record_declined() -> Path:
    """Write the note unless it exists, and return its path. The text is fixed: it says what the
    note is and that deleting it brings the offer back."""
    path = declined_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DECLINED_TEXT)
    return path


def stages_for(privacy_review: bool) -> tuple[str, ...]:
    """STAGES, without "privacy" when the review is off."""
    return STAGES if privacy_review else tuple(s for s in STAGES if s != "privacy")


def _check(layer: str, tiers: dict, stages: dict, stage_names: tuple[str, ...] = STAGES) -> None:
    problems = []
    for key, value in tiers.items():
        if key not in TIERS:
            problems.append(f"{layer}: unknown tier '{key}' (tiers are {', '.join(TIERS)})")
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{layer}: tier '{key}' needs a model name")
    for key, value in stages.items():
        if key not in stage_names:
            problems.append(f"{layer}: unknown stage '{key}' (stages are {', '.join(stage_names)})")
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{layer}: stage '{key}' needs a tier or a model name")
    if problems:
        raise SettingsError("; ".join(problems))


def load_user() -> dict:
    """The user's file as {"tiers": {...}, "stages": {...}, "run": {...}, "retry": {...}, "review": {...}};
    empty sections when absent. [review] only takes privacy, true or false."""
    path = config_path()
    if not path.is_file():
        return {"tiers": {}, "stages": {}, "run": {}, "retry": {}, "review": {}}
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise SettingsError(f"{path}: not valid TOML ({exc})") from None
    unknown = set(data) - {"tiers", "stages", "run", "retry", "review"}
    if unknown:
        raise SettingsError(f"{path}: unknown section(s) {', '.join(sorted(unknown))} "
                            "(sections are tiers, stages, retry, review, run)")
    if not isinstance(data.get("review", {}), dict):
        raise SettingsError(f"{path}: [review] must be a section holding privacy = true or false")
    out = {k: dict(data.get(k) or {}) for k in ("tiers", "stages", "run", "retry", "review")}
    _check(str(path), out["tiers"], out["stages"])
    if set(out["run"]) - {"model_cmd"}:
        raise SettingsError(f"{path}: [run] only takes model_cmd")
    if set(out["retry"]) - {"escalate_after"}:
        raise SettingsError(f"{path}: [retry] only takes escalate_after")
    if "escalate_after" in out["retry"]:
        _check_escalate(str(path), out["retry"]["escalate_after"])
    if set(out["review"]) - {"privacy"}:
        raise SettingsError(f"{path}: [review] only takes privacy")
    if "privacy" in out["review"] and not isinstance(out["review"]["privacy"], bool):
        raise SettingsError(f"{path}: [review] privacy must be true or false")
    return out


def privacy_default(user: dict) -> bool:
    """Whether a new plan gets the privacy review when no flag says otherwise."""
    return (user.get("review") or {}).get("privacy", DEFAULT_PRIVACY_REVIEW)


def privacy_choice(user: dict, flag: bool | None) -> tuple[bool, str]:
    """Whether a new plan gets the privacy review, and where that comes from: the flag when one is
    given ("command line"), else [review] privacy in the user's file ("config"), else off ("default")."""
    if flag is not None:
        return flag, "command line"
    review = user.get("review") or {}
    if "privacy" in review:
        return review["privacy"], "config"
    return DEFAULT_PRIVACY_REVIEW, "default"


def _check_escalate(layer: str, value) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SettingsError(f"{layer}: escalate_after must be a whole number, 0 or more (0 turns it off)")


def parse_flags(models: list[str] | None, tiers: list[str] | None, escalate_after: int | None = None,
                privacy_review: bool = False) -> dict:
    """``--model design=sonnet``, ``--tier strong=claude-opus-5-5`` and ``--escalate-after N``
    as a settings layer. A stage the plan doesn't run is an unknown stage."""
    def pairs(items, flag):
        out = {}
        for item in items or []:
            key, sep, value = item.partition("=")
            if not sep or not key.strip() or not value.strip():
                raise SettingsError(f"{flag} {item!r}: write it as NAME=VALUE")
            out[key.strip()] = value.strip()
        return out
    layer = {"tiers": pairs(tiers, "--tier"), "stages": pairs(models, "--model"), "run": {}, "retry": {}}
    _check("command line", layer["tiers"], layer["stages"], stages_for(privacy_review))
    if escalate_after is not None:
        _check_escalate("--escalate-after", escalate_after)
        layer["retry"]["escalate_after"] = escalate_after
    return layer


def resolve(*layers: tuple[str, dict], privacy_review: bool = False) -> dict:
    """Merge (name, layer) pairs over the defaults. The privacy stage is in the result only when
    ``privacy_review`` is true; a layer's privacy entry is left out otherwise. Returns the plan's settings:
    {"tiers": {tier: model}, "stages": {stage: tier-or-model}, "run": {...}, "retry": {...},
    "source": {key: layer}}."""
    tiers, stages, run = dict(DEFAULT_TIERS), dict(DEFAULT_STAGES), {}
    retry = {"escalate_after": DEFAULT_ESCALATE_AFTER}
    if privacy_review:
        stages["privacy"] = DEFAULT_PRIVACY_STAGE
    source = ({f"tiers.{k}": "default" for k in tiers} | {f"stages.{k}": "default" for k in stages}
              | {"retry.escalate_after": "default"})
    for name, layer in layers:
        for k, v in (layer.get("tiers") or {}).items():
            tiers[k] = v
            source[f"tiers.{k}"] = name
        for k, v in (layer.get("stages") or {}).items():
            if k == "privacy" and not privacy_review:
                continue
            stages[k] = v
            source[f"stages.{k}"] = name
        for k, v in (layer.get("run") or {}).items():
            run[k] = v
            source[f"run.{k}"] = name
        for k, v in (layer.get("retry") or {}).items():
            retry[k] = v
            source[f"retry.{k}"] = name
    return {"tiers": tiers, "stages": stages, "run": run, "retry": retry, "source": source}


def model_for(settings: dict, stage: str) -> tuple[str, str]:
    """(model, tier) for a stage; tier is "" when the stage names a model directly."""
    default = DEFAULT_PRIVACY_STAGE if stage == "privacy" else DEFAULT_STAGES.get(stage, "standard")
    value = settings["stages"].get(stage) or default
    if value in TIERS:
        return settings["tiers"].get(value) or DEFAULT_TIERS[value], value
    return value, ""


def escalate_after(settings: dict) -> int:
    return (settings.get("retry") or {}).get("escalate_after", DEFAULT_ESCALATE_AFTER)


def model_for_attempt(settings: dict, stage: str, rejections: int) -> tuple[str, str, str]:
    """(model, tier, base model) for a stage's next attempt after ``rejections`` in a row since
    it was last accepted. The model differs from the base model once it has escalated."""
    base, tier = model_for(settings, stage)
    after = escalate_after(settings)
    if not tier or not after:
        return base, tier, base
    for _ in range(rejections // after):
        if tier not in NEXT_TIER:
            break
        tier = NEXT_TIER[tier]
    return (settings["tiers"].get(tier) or DEFAULT_TIERS[tier]), tier, base


def for_plan(plan) -> dict:
    """A plan's saved settings; a plan scanned before 1.1 gets the defaults."""
    saved = plan.meta.get("models")
    return saved if saved else resolve(privacy_review=plan.privacy_review)


def save_for_plan(plan, settings: dict) -> None:
    plan.meta["models"] = settings
    plan.save()


def command_for(template: str, model: str) -> str:
    """``claude -p --model {model}`` with the stage's model in place; a command without
    ``{model}`` is used as it is, for every stage."""
    return template.replace("{model}", model) if "{model}" in template else template


def brief(settings: dict, privacy_review: bool, privacy_source: str) -> str:
    """One line for people: the privacy review choice and where it comes from, then each model with
    the stages that run on it. The privacy stage is named only when the review is on."""
    where = {"default": "by default", "config": "from your settings file",
             "command line": "from the command line"}.get(privacy_source, privacy_source)
    groups: dict[str, list[str]] = {}
    rank: dict[str, int] = {}
    for stage in stages_for(privacy_review):
        model, tier = model_for(settings, stage)
        groups.setdefault(model, []).append(stage)
        rank[model] = min(rank.get(model, 3), TIERS.index(tier) if tier else 3)
    parts = [f"{model} for {', '.join(stages)}"
             for model, stages in sorted(groups.items(), key=lambda g: rank[g[0]])]
    return "; ".join([f"privacy review {'on' if privacy_review else 'off'} ({where})", *parts])


def table(settings: dict) -> list[str]:
    """One line per stage for people: stage, model, tier, where the setting came from."""
    lines = []
    for stage in STAGES:
        if stage == "privacy" and "privacy" not in settings["stages"]:
            continue
        model, tier = model_for(settings, stage)
        src = settings.get("source", {}).get(f"stages.{stage}", "default")
        default = DEFAULT_PRIVACY_STAGE if stage == "privacy" else DEFAULT_STAGES.get(stage)
        if src == "default" and settings["stages"].get(stage) != default:
            src = "the default when the plan was scanned"       # defaults change between versions
        via = f"{tier} tier" if tier else "set directly"
        tier_src = settings.get("source", {}).get(f"tiers.{tier}", "default") if tier else src
        lines.append(f"  {stage:<10} {model:<24} {via} (stage from {src}"
                     + (f", tier from {tier_src})" if tier else ")"))
    after = escalate_after(settings)
    lines.append(f"  a stage moves up one tier after {after} rejections in a row" if after
                 else "  escalation is off: a rejected stage retries on the same model")
    return lines
