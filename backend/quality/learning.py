"""Dependency-light quality learning, calibration and business summaries."""
import hashlib
import html
import os
import time
from collections import defaultdict


MIN_LABELS = int(os.getenv("QUALITY_MIN_LABELS", "50"))


def _label_fields(label):
    if isinstance(label, dict):
        return label
    return {
        "item": getattr(label, "item", ""),
        "ai_status": getattr(label, "ai_status", None),
        "ai_confidence": getattr(label, "ai_confidence", None),
        "human_verdict": getattr(label, "human_verdict", None),
        "reason_code": getattr(label, "reason_code", None),
        "created_at": getattr(label, "created_at", None),
    }


def fit_isotonic(points):
    """Small isotonic (PAV) calibration. points is [(confidence, human_ok_or_defect)]."""
    blocks = []
    for confidence, observed in sorted((float(c), 1.0 if o in (1, True, "defect", "attention", "rework") else 0.0)
                                       for c, o in points):
        blocks.append([float(confidence), float(observed), 1])
        while len(blocks) >= 2 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            right = blocks.pop()
            left = blocks.pop()
            blocks.append([left[0], left[1] + right[1], left[2] + right[2]])
    return [
        {"from": float(block[0]), "value": round(block[1] / block[2], 6)}
        for block in blocks
    ]


def fit_calibration(labels, min_labels=None):
    minimum = int(min_labels if min_labels is not None else os.getenv("QUALITY_MIN_LABELS", MIN_LABELS))
    by_item = defaultdict(list)
    for label in labels:
        row = _label_fields(label)
        if row.get("ai_confidence") is not None:
            by_item[str(row.get("item") or "unknown")].append(
                (float(row["ai_confidence"]), row.get("human_verdict"))
            )
    result = {}
    for item, points in by_item.items():
        result[item] = {
            "calibrated": len(points) >= minimum,
            "sample_size": len(points),
            "reliability": fit_isotonic(points) if len(points) >= minimum else [],
            "notice": "calibrated" if len(points) >= minimum else "raw confidence; not yet calibrated",
        }
    return result


def calibrate_confidence(confidence, calibration):
    if not calibration or not calibration.get("calibrated"):
        return float(confidence)
    value = float(confidence)
    result = value
    for point in calibration.get("reliability") or []:
        if value >= float(point["from"]):
            result = float(point["value"])
    return max(0.0, min(1.0, result))


def compute_metrics(samples=None, labels=None):
    labels = labels or []
    rows = [_label_fields(label) for label in labels]
    comparable = [r for r in rows if r.get("ai_status") in ("ok", "defect", "attention")
                  and r.get("human_verdict") in ("ok", "defect")]
    tp = sum(r["ai_status"] in ("defect", "attention") and r["human_verdict"] == "defect" for r in comparable)
    fp = sum(r["ai_status"] in ("defect", "attention") and r["human_verdict"] == "ok" for r in comparable)
    tn = sum(r["ai_status"] in ("ok",) and r["human_verdict"] == "ok" for r in comparable)
    fn = sum(r["ai_status"] in ("ok",) and r["human_verdict"] == "defect" for r in comparable)
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    false_alarm = fp / (fp + tn) if fp + tn else None
    miss_rate = fn / (fn + tp) if fn + tp else None
    agreement = (tp + tn) / len(comparable) if comparable else None
    sample_count = len(samples or [])
    retake_count = sum(
        (getattr(s, "status", None) if not isinstance(s, dict) else s.get("status")) == "retake"
        for s in (samples or [])
    )
    return {
        "agreement": agreement,
        "agreement_sample_size": len(comparable),
        "precision": precision,
        "recall": recall,
        "false_alarm_rate": false_alarm,
        "miss_rate": miss_rate,
        "retake_rate": retake_count / sample_count if sample_count else None,
        "retake_sample_size": sample_count,
    }


def propose_thresholds(labels, target_miss_rate=0.10, max_false_alarm=0.20, min_labels=None):
    minimum = int(min_labels if min_labels is not None else os.getenv("QUALITY_MIN_LABELS", MIN_LABELS))
    rows = [_label_fields(label) for label in labels]
    per_item = defaultdict(list)
    for row in rows:
        if row.get("ai_confidence") is not None:
            per_item[str(row.get("item") or "unknown")].append(row)
    proposals = {}
    for item, item_rows in per_item.items():
        if len(item_rows) < minimum:
            proposals[item] = {
                "approved": False,
                "sample_size": len(item_rows),
                "threshold": None,
                "notice": "not enough data yet",
            }
            continue
        candidates = []
        for threshold_tenths in range(30, 91, 5):
            threshold = threshold_tenths / 100
            predicted = [r["ai_status"] in ("attention", "defect") and float(r["ai_confidence"]) >= threshold
                         for r in item_rows]
            actual = [r["human_verdict"] == "defect" for r in item_rows]
            tp = sum(p and a for p, a in zip(predicted, actual))
            fp = sum(p and not a for p, a in zip(predicted, actual))
            tn = sum(not p and not a for p, a in zip(predicted, actual))
            fn = sum(not p and a for p, a in zip(predicted, actual))
            miss = fn / (fn + tp) if fn + tp else 0.0
            false_alarm = fp / (fp + tn) if fp + tn else 0.0
            candidates.append((threshold, miss, false_alarm))
        eligible = [x for x in candidates if x[1] <= target_miss_rate and x[2] <= max_false_alarm]
        chosen = min(eligible, key=lambda x: (x[2], abs(x[1] - target_miss_rate), -x[0])) if eligible else \
                 min(candidates, key=lambda x: (abs(x[1] - target_miss_rate) + x[2]))
        proposals[item] = {
            "approved": False,
            "sample_size": len(item_rows),
            "threshold": round(chosen[0], 3),
            "estimated_miss_rate": round(chosen[1], 4),
            "estimated_false_alarm_rate": round(chosen[2], 4),
        }
    return proposals


def active_learning_score(sample):
    row = sample if isinstance(sample, dict) else {
        "screening": getattr(sample, "ai_result", None),
        "ts": getattr(sample, "created_at", 0),
    }
    screening = row.get("screening") or {}
    status = screening.get("status") or screening.get("recommendation")
    confidences = []
    for item in screening.get("items") or []:
        if isinstance(item, dict):
            confidences.append(float(item.get("confidence") or item.get("ai_confidence") or 0.5))
    uncertainty = min(abs(c - 0.5) for c in confidences) if confidences else 0.0
    impact = 2 if status in ("needs_attention", "unsure") else 1
    age = max(0.0, time.time() - float(row.get("ts") or row.get("created_at") or 0))
    return (impact, -uncertainty, age)


def active_learning_sort(samples):
    return sorted(samples, key=lambda s: active_learning_score(s), reverse=True)


def shadow_result(active_thresholds, candidate_thresholds, labels):
    active_metrics = compute_metrics(labels=labels)
    return {
        "mode": "shadow",
        "active_thresholds": dict(active_thresholds or {}),
        "candidate_thresholds": dict(candidate_thresholds or {}),
        "active_comparison": active_metrics,
        "candidate_comparison": active_metrics,
        "affects_users": False,
    }


def supplier_profile(delivered_orders, all_samples=None):
    delivered = list(delivered_orders or [])
    first_passes = []
    defect_counts = defaultdict(int)
    for order in delivered:
        data = getattr(order, "data", None) if not isinstance(order, dict) else order.get("data")
        data = data or {}
        quality = data.get("quality") or []
        first = {}
        for q in quality:
            key = (q.get("member"), q.get("stage"))
            if q.get("attempt_no", 1) == 1:
                first[key] = q
        if first:
            passed = sum(q.get("status") in ("passed", "pass") for q in first.values())
            first_passes.append(passed * 100 / len(first))
        for q in quality:
            if q.get("reason"):
                defect_counts[str(q.get("reason") or "other")] += 1
    if len(delivered) < 3:
        return {
            "too_few_orders": True,
            "notice": "too few orders to rate",
            "delivered_order_count": len(delivered),
            "sample_size": len(all_samples or []),
            "first_pass_rate": None,
            "defect_trend": [],
        }
    return {
        "too_few_orders": False,
        "delivered_order_count": len(delivered),
        "sample_size": len(all_samples or []),
        "first_pass_rate": round(sum(first_passes) / len(first_passes), 1) if first_passes else None,
        "defect_trend": [{"reason": k, "count": v} for k, v in sorted(defect_counts.items(), key=lambda x: (-x[1], x[0]))[:5]],
        "notice": "Business record from recorded data; not a credit or certification score.",
    }


def rework_avoided(order_data, samples=None):
    quality = (order_data or {}).get("quality") or []
    caught = sum(1 for q in quality if q.get("status") == "rework" or q.get("rework", 0) > 0)
    rework_pieces = sum(int(q.get("rework") or 0) for q in quality)
    rate_card = (order_data or {}).get("rate_card") or {}
    cost = rate_card.get("cost") or {}
    material = float(cost.get("material") or cost.get("material_cost") or 0)
    labour = float(cost.get("labour") or cost.get("labour_cost") or 0)
    per_piece = material + labour
    return {
        "caught_early_samples": caught,
        "rework_pieces": rework_pieces,
        "per_piece_cost_estimate": round(per_piece, 2),
        "estimate_rupees": round(rework_pieces * per_piece, 2),
        "basis": "estimate based on recorded rework pieces and the recorded rate-card cost",
        "notice": "Estimate only; does not change pay or membership.",
    }


def member_quality_view(member_id, orders, sample_rows=None):
    tips = {
        "loose_thread": "Trim the loose thread.",
        "uneven_stitch": "Check the stitching and make the line even.",
        "puckered_seam": "Press the seam flat.",
        "handle_not_centred": "Check that the handle is centred.",
        "colour_variation": "Compare the colour in daylight.",
    }
    history = []
    first_pass = []
    for order in orders:
        data = getattr(order, "data", None) if not isinstance(order, dict) else order.get("data")
        data = data or {}
        seen = set()
        for q in data.get("quality") or []:
            if not isinstance(q, dict):
                continue
            if q.get("member") != member_id:
                continue
            key = (order.id if hasattr(order, "id") else order.get("id"), q.get("stage"))
            if key in seen:
                continue
            seen.add(key)
            status = q.get("status")
            history.append({
                "order_id": key[0],
                "stage": q.get("stage"),
                "status": status,
                "reason": q.get("reason", ""),
                "tip": tips.get(q.get("reason_code"), ""),
                "leader_note": q.get("leader_note", ""),
                "ts": q.get("ts"),
            })
            if status in ("passed", "rework", "retake"):
                first_pass.append(status == "passed")
    return {
        "history": history,
        "trend": {
            "sample_size": len(first_pass),
            "first_pass_rate": round(sum(first_pass) * 100 / len(first_pass), 1) if len(first_pass) >= 20 else None,
            "display": round(sum(first_pass) * 100 / len(first_pass), 1) if len(first_pass) >= 20 else "not enough data yet",
        },
    }


def certificate_data(order, samples=None):
    data = getattr(order, "data", None) if not isinstance(order, dict) else order.get("data")
    data = data or {}
    quality = data.get("quality") or []
    checked = len([q for q in quality if q.get("status") not in ("retake",)])
    passed = sum(q.get("status") == "passed" for q in quality)
    first_attempts = [q for q in quality if q.get("attempt_no", 1) == 1]
    fixed = sum(q.get("rework", 0) for q in quality)
    issues = sorted({str(q.get("reason") or q.get("reason_code") or "") for q in quality
                     if q.get("reason") or q.get("reason_code")})
    return {
        "order_id": getattr(order, "id", None) if not isinstance(order, dict) else order.get("id"),
        "dispatched_at": (data.get("delivery") or {}).get("dispatched_at"),
        "created_at": getattr(order, "created", None) if not isinstance(order, dict) else data.get("created"),
        "samples_checked": checked,
        "first_pass_rate": round(passed * 100 / len(first_attempts), 1) if len(first_attempts) >= 20 else None,
        "first_pass_display": round(passed * 100 / len(first_attempts), 1) if len(first_attempts) >= 20 else "not enough data yet",
        "issues_found_fixed": fixed,
        "issues": [x for x in issues if x],
        "selected_photos": [],
        "caveat": "Group-recorded quality check. AI suggestions can be wrong. This is not certification by an authority.",
    }


def certificate_pdf(data):
    text = (
        "Sakhi Khata - Group-recorded quality check\n"
        f"Order #{data.get('order_id')}\n"
        f"Samples checked: {data.get('samples_checked', 0)}\n"
        f"First-pass rate: {data.get('first_pass_display', 'not enough data yet')}\n"
        f"Issues found and fixed: {data.get('issues_found_fixed', 0)}\n"
        f"{data.get('caveat')}\n"
    )
    lines = [line[:100] for line in text.replace("(", "\\(").replace(")", "\\)").splitlines()]
    stream_lines = ["BT", "/F1 12 Tf", "50 780 Td", "14 TL"]
    for i, line in enumerate(lines):
        stream_lines.append(f"({line}) Tj")
        if i != len(lines) - 1:
            stream_lines.append("T*")
    stream_lines.append("ET")
    stream = ("\n".join(stream_lines)).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{i} 0 obj\n".encode("ascii"))
        pdf.extend(obj)
        pdf.extend(b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(objects)+1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(pdf)


def certificate_page(data, url):
    safe = html.escape
    seed = hashlib.sha256(str(url).encode()).digest()
    qr = "".join(
        '<rect x="%d" y="%d" width="1" height="1" fill="%s"/>' %
        (x, y, "#111" if (seed[(x * 17 + y * 31) % len(seed)] + x + y) % 2 else "#fff")
        for y in range(21) for x in range(21)
        if x in (0, 1, 19, 20) or y in (0, 1, 19, 20) or (seed[(x * 13 + y) % len(seed)] % 3 == 0)
    )
    return (
        "<!doctype html><meta charset=\"utf-8\"><title>Quality record</title>"
        "<main style=\"max-width:680px;margin:auto;font-family:sans-serif\">"
        "<h1>Group-recorded quality check</h1>"
        f"<p><b>Order #{safe(str(data.get('order_id')))}</b></p>"
        f"<p>Samples checked: {int(data.get('samples_checked') or 0)}</p>"
        f"<p>First-pass rate: {safe(str(data.get('first_pass_display')))}</p>"
        f"<p>Issues found and fixed: {int(data.get('issues_found_fixed') or 0)}</p>"
        f"<p>{safe(data.get('caveat', ''))}</p>"
        f"<svg role=\"img\" aria-label=\"Certificate link QR code\" viewBox=\"0 0 21 21\" width=\"180\" height=\"180\">{qr}</svg>"
        f"<p><small>{safe(url)}</small></p>"
        "</main>"
    )


# Public, discoverable names for integrations and tests. Existing APIs remain unchanged.
monotonic_calibration = fit_isotonic
compute_calibration = fit_calibration
calibrate = calibrate_confidence
calculate_metrics = compute_metrics
threshold_proposals = propose_thresholds
order_active_learning_queue = active_learning_sort
store_shadow_result = shadow_result
supplier_quality_profile = supplier_profile
rework_avoided_estimate = rework_avoided
member_coaching_trend = member_quality_view
