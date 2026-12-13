import base64
import io
import json
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw

import screening
from tools import eval_quality
from tools import export_quality_dataset
from quality.agents.zoom import review_crops


def _usable_photo():
    image = Image.new("RGB", (400, 400), (220, 220, 220))
    draw = ImageDraw.Draw(image)
    for x in range(0, 400, 20):
        draw.line((x, 0, x, 399), fill=(80, 80, 80), width=5)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()


def _vision_reply(result="met", request_zoom=False):
    reply = {
        "photo_usable": True,
        "summary": "Visible sample.",
        "items": [{"id": "c1", "result": result, "confidence": 0.8, "note": "Visible seam."}],
    }
    if request_zoom:
        reply["zoom_requests"] = [{"box": [0.1, 0.1, 0.6, 0.6], "items": ["c1"]}]
    return reply


def test_optional_zoom_is_bounded_and_disagreement_falls_back_to_unsure(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake")
    responses = [_vision_reply("met", True), _vision_reply("possible_defect")]
    calls = []

    def fake_vision(photo, prompt):
        calls.append((photo, prompt))
        return responses.pop(0)

    monkeypatch.setattr(screening, "_vision", fake_vision)
    result = screening.screen(_usable_photo(), [{"id": "c1", "text": "Check seam"}],
                              zoom_enabled=True, zoom_max_calls=3)

    assert len(calls) == 2
    assert calls[1][0].startswith("data:image/jpeg;base64,")
    assert "close-up crop" in calls[1][1]
    assert result["items"][0]["result"] == "cannot_tell"
    assert result["items"][0]["confidence"] == "low"
    assert result["zoom"]["calls"] == 2
    assert result["zoom"]["crops"] == 1
    assert result["zoom"]["estimated_cost_usd"] <= 0.03


def test_zoom_call_and_cost_budgets_skip_extra_calls(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake")
    calls = []

    def fake_vision(photo, prompt):
        calls.append(photo)
        return _vision_reply(request_zoom=True)

    monkeypatch.setattr(screening, "_vision", fake_vision)
    result = screening.screen(_usable_photo(), [{"id": "c1", "text": "Check seam"}],
                              zoom_enabled=True, zoom_max_calls=1)
    assert len(calls) == 1
    assert result["zoom"]["status"] == "call_budget_exhausted"
    assert result["items"][0]["result"] == "met"

    result = screening.screen(_usable_photo(), [{"id": "c1", "text": "Check seam"}],
                              zoom_enabled=True, zoom_cost_budget_usd=0.015)
    assert len(calls) == 2
    assert result["zoom"]["status"] == "cost_budget_exhausted"
    assert result["zoom"]["estimated_cost_usd"] <= 0.015

    result = screening.screen(_usable_photo(), [{"id": "c1", "text": "Check seam"}],
                              zoom_enabled=True, zoom_cost_budget_usd=0.005)
    assert len(calls) == 2
    assert result["zoom"]["status"] == "budget_exhausted"
    assert result["zoom"]["calls"] == 0


def test_zoom_rejects_invalid_boxes_and_crop_failure_keeps_initial_result(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "fake")
    calls = []

    def invalid_box(photo, prompt):
        calls.append(photo)
        return {**_vision_reply(request_zoom=True),
                "zoom_requests": [
                    {"box": [-0.2, 0.1, 0.8, 0.8], "items": ["c1"]},
                    {"box": [0.1, 0.1, 0.8, 0.8], "items": [{}]},
                ]}

    monkeypatch.setattr(screening, "_vision", invalid_box)
    result = screening.screen(_usable_photo(), [{"id": "c1", "text": "Check seam"}], zoom_enabled=True)
    assert len(calls) == 1
    assert result["zoom"]["status"] == "no_requests"
    assert result["items"][0]["result"] == "met"

    def crop_error(photo, prompt):
        if "close-up crop" in prompt:
            raise RuntimeError("offline")
        return _vision_reply("met", True)

    monkeypatch.setattr(screening, "_vision", crop_error)
    result = screening.screen(_usable_photo(), [{"id": "c1", "text": "Check seam"}], zoom_enabled=True)
    assert result["zoom"]["status"] == "partial"
    assert result["zoom"]["calls"] == 2
    assert result["items"][0]["result"] == "met"


def test_zoom_time_budget_prevents_any_extra_crop_call():
    initial = _vision_reply(request_zoom=True)
    initial["_validated"] = {
        "items": [{"id": "c1", "result": "met", "confidence": "high", "note": "Seam visible"}]
    }

    def should_not_call(*_):
        raise AssertionError("time budget should prevent the crop request")

    import time
    result = review_crops("data:image/jpeg;base64,", initial,
                          [{"id": "c1", "text": "Check seam"}], should_not_call,
                          started_at=time.monotonic() - 21, max_seconds=20)
    assert result["status"] == "time_budget_exhausted"
    assert result["calls"] == 1 and result["crops"] == 0


def test_dataset_export_requires_image_and_consent_flags_and_omits_linkable_fields():
    root = Path(".phase5-export-" + uuid.uuid4().hex)
    source = root / "source"
    output = root / "out"
    source.mkdir(parents=True)
    image_path = source / "sample.jpg"
    Image.new("RGB", (80, 80), "green").save(image_path, format="JPEG")
    image = SimpleNamespace(consent_ok=True, faces_blurred=True,
                            storage_key=str(image_path.resolve().relative_to(Path.cwd())))
    labels = [SimpleNamespace(item="c1", ai_status="defect", ai_confidence=0.8,
                              human_verdict="defect", reason_code="private free text")]
    nonconsented = SimpleNamespace(consent_ok=False, faces_blurred=True, storage_key=image.storage_key)
    not_blurred = SimpleNamespace(consent_ok=True, faces_blurred=False, storage_key=image.storage_key)
    try:
        result = export_quality_dataset.export_records([(image, labels), (nonconsented, labels),
                                                        (not_blurred, labels)],
                                                        output, storage_root=source)
        manifest = (output / "labels.jsonl").read_text(encoding="utf-8").splitlines()
        row = json.loads(manifest[0])
        assert result["exported_images"] == 1 and result["skipped_images"] == 2
        assert "sample_id" not in row and "reason_code" not in row
        assert row["labels"][0]["item"] == "c1"
        assert (output / row["image"]).is_file()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_evaluation_report_has_item_agent_ablation_calibration_cost_and_caveats():
    records = eval_quality.make_synthetic_records()
    report = eval_quality.evaluate(records, dataset_type="synthetic", min_calibration_labels=50)
    assert report["dataset_size"] == 75
    assert report["per_agent_item_metrics"]["vision"]["stitching"]["n"] == 75
    assert "without_vision" in report["ablations"]
    calibration = report["calibration_effects"]["vision"]["stitching"]
    assert calibration["calibrated"] is True
    assert calibration["test_sample_size"] > 0
    assert report["latency_and_cost"]["end_to_end_latency_ms"]["mean"] > 0
    assert report["latency_and_cost"]["estimated_cost_usd"]["total"] > 0
    assert "not measured evidence" in report["caveat"]


def test_evaluation_small_dataset_labels_raw_calibration_and_reports_abstention():
    records = [{
        "truth": {"stitching": "defect"},
        "predictions": {"vision": {"stitching": {"status": "unsure", "confidence": 0.5}}},
    }]
    report = eval_quality.evaluate(records, dataset_type="real", min_calibration_labels=50)
    assert report["per_agent_item_metrics"]["vision"]["stitching"]["n"] == 0
    assert report["calibration_effects"] == {}
    assert "supplied labeled dataset" in report["caveat"]
