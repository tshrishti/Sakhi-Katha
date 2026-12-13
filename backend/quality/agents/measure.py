"""Size measurement from the printed Sakhi ArUco card; never estimates without it."""
import cv2
import numpy as np

from ..schemas import ItemResult
from .vision import detect_card, image_rgb, original_region, rectify_plane, segment_on_card, segment_outside_card


def _unsure(note):
    return ItemResult("size", "unsure", 0.0, note, source="measure", measured=None)


def check(photo, target=None, tolerance_pct=5.0):
    """Measure a plain-background item beside the card, in cm, or return unsure."""
    try:
        rgb = image_rgb(photo)
        if rgb is None:
            return _unsure("The photo could not be read; size was not estimated.")
        card = detect_card(rgb)
        if card is None:
            return _unsure("No Sakhi measuring card was seen; size was not estimated.")
        rectified = rectify_plane(rgb, card)
        if rectified is None:
            return _unsure("The measuring card perspective was unclear; size was not estimated.")
        contour = segment_outside_card(rgb, rectified)
        if contour is None:
            contour = segment_on_card(rectified)
        if contour is None:
            return _unsure("The item could not be separated from the background; size was not estimated.")
        points = contour.reshape(-1, 2).astype(np.float32) / float(rectified["scale"])
        width_mm, height_mm = cv2.minAreaRect(points)[1]
        dimensions = sorted((float(width_mm) / 10.0, float(height_mm) / 10.0), reverse=True)
        if min(dimensions) <= 0.1 or max(dimensions) > 400:
            return _unsure("The item boundary was unclear; size was not estimated.")
        uncertainty = min(8.0, max(3.0, 2.0 + card["edge_cv"] * 8.0))
        measured = {
            "length_cm": round(dimensions[0], 1),
            "width_cm": round(dimensions[1], 1),
            "uncertainty_pct": round(uncertainty, 1),
            "uncertainty_cm": round(max(dimensions) * uncertainty / 100.0, 1),
            "tolerance_pct": round(float(tolerance_pct), 1),
        }
        target = target if isinstance(target, dict) else {}
        target_length = _positive_number(target.get("length_cm"))
        target_width = _positive_number(target.get("width_cm"))
        target_dimension = _positive_number(target.get("target_cm"))
        if target_dimension is not None and target_length is None:
            target_length = target_dimension
        if target_length is not None:
            measured["target_length_cm"] = target_length
        if target_width is not None:
            measured["target_width_cm"] = target_width
        measured["effective_tolerance_pct"] = round(float(tolerance_pct) + uncertainty, 1)
        status = "ok"
        note = f"Measured about {dimensions[0]:.1f} × {dimensions[1]:.1f} cm (±{uncertainty:.0f}% estimated uncertainty)."
        if target_length is not None or target_width is not None:
            if not _within(dimensions, target_length, target_width, tolerance_pct + uncertainty):
                status = "attention"
                note = "Measured size appears outside the requested range after allowing for measurement uncertainty."
            else:
                note = f"Measured about {dimensions[0]:.1f} × {dimensions[1]:.1f} cm; uncertainty is ±{uncertainty:.0f}%."
        return ItemResult("size", status, round(max(0.55, 0.9 - uncertainty / 30), 2), note,
                          region=original_region(contour, rectified, rgb), source="measure", measured=measured)
    except Exception:
        return _unsure("The measuring card check could not be completed; size was not estimated.")


def _positive_number(value):
    try:
        value = float(value)
        return round(value, 1) if np.isfinite(value) and value > 0 else None
    except (TypeError, ValueError):
        return None


def _within(actual, target_length, target_width, tolerance_pct):
    if target_length is None and target_width is None:
        return True
    if target_length is not None and target_width is None:
        return abs(actual[0] - target_length) <= target_length * tolerance_pct / 100.0
    if target_width is not None and target_length is None:
        return abs(actual[1] - target_width) <= target_width * tolerance_pct / 100.0
    direct = (abs(actual[0] - target_length) <= target_length * tolerance_pct / 100.0
              and abs(actual[1] - target_width) <= target_width * tolerance_pct / 100.0)
    reverse = (abs(actual[0] - target_width) <= target_width * tolerance_pct / 100.0
               and abs(actual[1] - target_length) <= target_length * tolerance_pct / 100.0)
    return direct or reverse
