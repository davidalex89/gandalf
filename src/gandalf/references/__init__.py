"""Privacy reference lists: the data category names and the NIST Privacy Framework Core items.

Both lists are shipped as JSON next to this module, copied unchanged from their published
sources, and are read once, on the first call that needs them. Only the privacy code paths
call these loaders, so a plan with the review off never opens the files.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
import json

HERE = Path(__file__).parent
CATEGORIES_FILE = "fides-data-categories.json"
CORE_FILE = "nist-privacy-framework-core.json"
OTHER_CATEGORY = "other"
CORE_CATEGORIES = ("ID.IM-P", "CT.PO-P", "CT.DM-P", "CT.DP-P", "CM.AW-P")


@cache
def _load(name: str) -> dict:
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def data_categories() -> tuple[str, ...]:
    """The category names a personal_data entry may use: the names in fides-data-categories.json,
    unchanged and in its order, then OTHER_CATEGORY."""
    return (*_load(CATEGORIES_FILE)["categories"], OTHER_CATEGORY)


def category_credit() -> str:
    """The credit for the category names, exactly as fides-data-categories.json states it."""
    return _load(CATEGORIES_FILE)["credit"]


@cache
def _core() -> tuple[dict, ...]:
    items = tuple({"id": i.get("id"), "text": i.get("text")} for i in _load(CORE_FILE)["items"])
    seen = set()
    for item in items:
        id_, text = item["id"], item["text"]
        if not isinstance(id_, str) or not id_.startswith(CORE_CATEGORIES):
            raise ValueError(f"{CORE_FILE}: item id {id_!r} doesn't start with one of "
                             f"{', '.join(CORE_CATEGORIES)}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{CORE_FILE}: item {id_} has no wording")
        if id_ in seen:
            raise ValueError(f"{CORE_FILE}: item id {id_} appears twice")
        seen.add(id_)
    return items


def privacy_core() -> tuple[dict, ...]:
    """The design-time NIST Privacy Framework 1.1 Core items a privacy fix may cite, as
    nist-privacy-framework-core.json lists them: {'id': ..., 'text': ...}, where text is the item's
    published wording, in its order. Raises ValueError naming the file when an item's id doesn't start
    with one of CORE_CATEGORIES, when an item's text is missing or empty, or when an id appears twice."""
    return tuple(dict(item) for item in _core())


def privacy_core_ids() -> frozenset[str]:
    """The ids of privacy_core(); a privacy fix's citation must be one of them."""
    return frozenset(item["id"] for item in _core())
