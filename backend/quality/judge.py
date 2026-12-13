"""Deterministic aggregation of agent evidence."""
import os

def judge(item_results, retake=None):
    if retake:
        return {"recommendation": "retake", "items": item_results, "summary": retake["reason"]}
    threshold = float(os.getenv("QUALITY_ATTENTION_THRESHOLD", "0.6"))
    attention = [r for r in item_results if r.status == "attention" and r.confidence >= threshold]
    if attention:
        return {"recommendation": "needs_attention", "items": item_results, "summary": attention[0].note}
    if item_results and all(r.status == "ok" and r.confidence >= 0.5 for r in item_results):
        return {"recommendation": "looks_ok", "items": item_results, "summary": "No obvious problems spotted in the photo."}
    return {"recommendation": "unsure", "items": item_results, "summary": "The sample needs a leader's check."}
