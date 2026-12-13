"""Deterministic first draft of an order's quality checklist."""
import re

MAX_ITEMS, MAX_LEN = 12, 140
GENERIC = [
    "Stitching is straight, even and tight (no skipped or loose stitches)",
    "No loose threads, frayed edges or open seams",
    "No stains, marks, holes or tears",
    "Colour is even across the piece",
]


def _clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:MAX_LEN]


def _normalise(items):
    rows, seen = [], set()
    for item in items:
        text = _clean(item.get("text") if isinstance(item, dict) else item)
        if text and text.lower() not in seen:
            seen.add(text.lower())
            rows.append(text)
    if not rows:
        raise ValueError("The checklist needs at least one criterion")
    return [{"id": f"c{i}", "text": text} for i, text in enumerate(rows[:MAX_ITEMS], 1)]


def build_checklist(order):
    """Draft buyer-specific criteria before the generic workmanship checks."""
    order = order or {}
    items = []
    if order.get("product"):
        items.append(f"Looks like the ordered product: {order['product']}")
    if order.get("size"):
        items.append(f"Size matches the order: {order['size']}")
    if order.get("colour"):
        items.append(f"Colour matches the order: {order['colour']}")
    specifications = order.get("specs") or order.get("specifications") or ""
    for part in re.split(r"[;,\n]+", str(specifications)):
        if _clean(part):
            items.append(f"Meets the buyer's specification: {_clean(part)}")
    if order.get("packaging"):
        items.append(f"Packaging as requested: {order['packaging']}")
    return _normalise(items + GENERIC)
