"""Runs the Phase 1 quality pipeline without database writes or user messages."""
from .intake import prepare
from .photo_qa import check as photo_qa
from .judge import judge
from .schemas import ItemResult

def run(photo, checklist=None, defect_check=None):
    prepared = prepare(photo)
    if not prepared:
        return {"recommendation": "unsure", "items": [], "summary": "The photo could not be read.", "prepared": None}
    qa = photo_qa(prepared)
    if qa["retake"]:
        return {"recommendation": "retake", "items": [], "summary": qa["reason"], "tip": qa["tip"], "prepared": prepared}
    items = []
    if defect_check:
        try:
            raw = defect_check(prepared["data_url"], checklist or [])
            if isinstance(raw, dict):
                for row in raw.get("items", []):
                    status = "ok" if row.get("result") in ("met", "ok") else "attention" if row.get("result") in ("possible_defect", "attention") else "unsure"
                    items.append(ItemResult(
                        item=row.get("id", ""),
                        status=status,
                        confidence=max(0.0, min(1.0, float(row.get("confidence", 0)))),
                        note=str(row.get("note", ""))[:140],
                        source="defect",
                    ))
        except Exception:
            pass
    if not items:
        items = [ItemResult(item="photo", status="unsure", confidence=0.5, note="The automatic check could not assess the piece.", source="photo_qa")]
    result = judge(items)
    result["prepared"] = prepared
    return result
