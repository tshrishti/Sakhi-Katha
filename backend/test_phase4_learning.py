import time

import db
from sqlalchemy import select

from quality import learning


def test_calibration_is_monotonic_and_requires_minimum_labels():
    labels = [
        {"item": "stitching", "ai_confidence": confidence,
         "human_verdict": "defect" if confidence >= 0.7 else "ok"}
        for confidence in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
    ]
    small = learning.fit_calibration(labels, min_labels=50)
    assert small["stitching"]["calibrated"] is False
    assert "not yet calibrated" in small["stitching"]["notice"]

    expanded = labels * 5
    calibrated = learning.fit_calibration(expanded, min_labels=50)
    reliability = calibrated["stitching"]["reliability"]
    values = [point["value"] for point in reliability]
    assert calibrated["stitching"]["calibrated"] is True
    assert values == sorted(values)


def test_threshold_proposal_and_shadow_never_change_users():
    labels = [
        {"item": "finish", "ai_status": "attention" if i % 4 else "ok",
         "ai_confidence": 0.7 if i % 4 else 0.3,
         "human_verdict": "defect" if i % 5 == 0 else "ok"}
        for i in range(50)
    ]
    proposal = learning.propose_thresholds(labels, min_labels=50)["finish"]
    assert proposal["approved"] is False
    assert 0.3 <= proposal["threshold"] <= 0.9

    shadow = learning.shadow_result({"finish": 0.6}, {"finish": 0.7}, labels)
    assert shadow["mode"] == "shadow"
    assert shadow["affects_users"] is False


def test_certificate_and_supplier_profile_are_caveated():
    data = {
        "id": 42,
        "data": {
            "quality": [
                {"attempt_no": 1, "status": "rework", "rework": 2, "reason": "Loose thread"},
                {"attempt_no": 2, "status": "passed", "rework": 0},
            ],
        },
    }
    certificate = learning.certificate_data(data)
    assert certificate["issues_found_fixed"] == 2
    assert "not certification" in certificate["caveat"]
    pdf = learning.certificate_pdf(certificate)
    assert pdf.startswith(b"%PDF-")

    profile = learning.supplier_profile([data] * 2)
    assert profile["too_few_orders"] is True
    assert "too few orders" in profile["notice"]
    assert "credit" not in profile["notice"]
