import cv2
import io
import numpy as np
from PIL import Image, ImageDraw
from pypdf import PdfReader

from quality.agents import colour, measure, shape
from quality.measuring_card import printable_pdf, render_card


def synthetic_scene(product=(40, 160, 50), dimensions_mm=(80, 40), perspective=True, noise=0, cast=None, on_card=False):
    card = np.asarray(render_card(4))
    height, width = 1100, 1500
    background = np.full((height, width, 3), (218, 218, 218), dtype=np.uint8)
    ch, cw = card.shape[:2]
    source = np.float32([[0, 0], [cw - 1, 0], [cw - 1, ch - 1], [0, ch - 1]])
    if perspective:
        destination = np.float32([[80, 100], [840, 140], [800, 700], [60, 660]])
    else:
        destination = np.float32([[80, 100], [920, 100], [920, 692], [80, 692]])
    transform = cv2.getPerspectiveTransform(source, destination)
    warped = cv2.warpPerspective(card, transform, (width, height), borderValue=(218, 218, 218))
    card_mask = cv2.warpPerspective(np.full((ch, cw), 255, dtype=np.uint8), transform, (width, height))
    scene = np.where(card_mask[:, :, None] > 0, warped, background).astype(np.uint8)
    item_w, item_h = dimensions_mm
    start_x, start_y = (60, 40) if on_card else (220, 40)
    local = np.float32([[[start_x * 4, start_y * 4], [(start_x + item_w) * 4, start_y * 4],
                         [(start_x + item_w) * 4, (start_y + item_h) * 4],
                         [start_x * 4, (start_y + item_h) * 4]]])
    polygon = cv2.perspectiveTransform(local, transform).reshape(-1, 2).astype(np.int32)
    cv2.fillConvexPoly(scene, polygon, tuple(int(x) for x in product))
    if cast:
        scene = np.clip(scene.astype(np.float32) * np.asarray(cast)[None, None, :], 0, 255).astype(np.uint8)
    if noise:
        rng = np.random.default_rng(42)
        scene = np.clip(scene.astype(np.int16) + rng.normal(0, noise, scene.shape), 0, 255).astype(np.uint8)
    return Image.fromarray(scene)


def test_measuring_card_pdf_is_printable_and_contains_all_four_markers():
    pdf = printable_pdf()
    assert pdf.startswith(b"%PDF-")
    page = PdfReader(io.BytesIO(pdf)).pages[0]
    assert abs(float(page.mediabox.width) - 595.28) < 1
    assert abs(float(page.mediabox.height) - 419.53) < 1
    card = render_card(4)
    gray = cv2.cvtColor(np.asarray(card), cv2.COLOR_RGB2GRAY)
    aruco = cv2.aruco
    dictionary = aruco.getPredefinedDictionary(aruco.DICT_4X4_50)
    if hasattr(aruco, "ArucoDetector"):
        corners, ids, _ = aruco.ArucoDetector(dictionary).detectMarkers(gray)
    else:
        corners, ids, _ = aruco.detectMarkers(gray, dictionary)
    assert ids is not None
    assert set(ids.flatten().tolist()) == {10, 11, 12, 13}


def test_measure_reads_perspective_card_and_widens_tolerance_for_uncertainty():
    photo = synthetic_scene(noise=1.5)
    result = measure.check(photo, {"length_cm": 8, "width_cm": 4}, tolerance_pct=5)
    assert result.status == "ok"
    assert abs(result.measured["length_cm"] - 8) <= 0.3
    assert abs(result.measured["width_cm"] - 4) <= 0.3
    assert result.measured["uncertainty_pct"] >= 2
    assert result.measured["effective_tolerance_pct"] > result.measured["tolerance_pct"]
    assert result.region and len(result.region) == 4


def test_measure_also_handles_an_item_placed_on_the_card():
    result = measure.check(synthetic_scene(on_card=True), {"length_cm": 8, "width_cm": 4})
    assert result.status == "ok"
    assert abs(result.measured["length_cm"] - 8) <= 0.3
    assert abs(result.measured["width_cm"] - 4) <= 0.3


def test_measure_wrong_size_flags_and_missing_card_never_invents_numbers():
    oversized = measure.check(synthetic_scene(dimensions_mm=(130, 100)), {"length_cm": 8, "width_cm": 4}, 5)
    assert oversized.status == "attention"
    assert "length_cm" in oversized.measured
    no_card = measure.check(Image.new("RGB", (500, 400), "white"), {"length_cm": 8})
    assert no_card.status == "unsure"
    assert no_card.measured is None
    assert "no sakhi measuring card" in no_card.note.lower()


def test_colour_uses_neutral_patch_and_ciede2000_against_reference():
    photo = synthetic_scene(product=(40, 160, 50), cast=(1.15, 0.8, 1.1))
    measured = measure.check(photo)
    good = colour.check(photo, "#28a032", measured.region, threshold_delta_e=8)
    bad = colour.check(photo, "#d02020", measured.region, threshold_delta_e=8)
    assert good.status == "ok"
    assert good.measured["delta_e_2000"] < 3
    assert bad.status == "attention"
    assert bad.measured["delta_e_2000"] > 8
    assert colour.delta_e_2000((50, 0, 0), (50, 0, 0)) == 0
    reference_pair = colour.delta_e_2000((50, 2.6772, -79.7751), (50, 0, -82.7485))
    assert abs(reference_pair - 2.0425) < 0.0001
    assert colour.check(photo, "#28a032", None).status == "unsure"
    assert colour.check(Image.new("RGB", (300, 300), "red"), "#28a032", [0.1, 0.1, 0.8, 0.8]).measured is None


def test_shape_compares_silhouettes_and_reports_unclear_backgrounds():
    photo_draw = Image.new("RGB", (200, 200), (230, 230, 230))
    draw = ImageDraw.Draw(photo_draw)
    draw.ellipse((52, 35, 148, 165), fill=(20, 40, 50))
    assert shape.check(photo_draw, reference=photo_draw).status == "ok"
    expected = np.zeros((200, 200), dtype=np.uint8)
    cv2.ellipse(expected, (100, 100), (48, 65), 0, 0, 360, 255, -1)
    same = shape.check(photo_draw, reference_mask=expected, item_mask=expected)
    changed_mask = np.zeros_like(expected)
    cv2.rectangle(changed_mask, (60, 35), (140, 165), 255, -1)
    changed = shape.check(photo_draw, reference_mask=expected, item_mask=changed_mask)
    points = [[0.5 + 0.24 * np.cos(angle), 0.5 + 0.325 * np.sin(angle)]
              for angle in np.linspace(0, 2 * np.pi, 40, endpoint=False)]
    outline = shape.check(photo_draw, reference={"outline": points}, item_mask=expected)
    assert same.status == "ok"
    assert changed.status == "attention"
    assert outline.status == "ok"
    assert same.region and same.measured["match_shapes_i1"] == 0
    assert shape.check(photo_draw).status == "unsure"
    clutter = Image.new("RGB", (200, 200), (230, 230, 230))
    clutter_draw = ImageDraw.Draw(clutter)
    clutter_draw.ellipse((10, 30, 90, 150), fill=(20, 40, 50))
    clutter_draw.ellipse((110, 30, 190, 150), fill=(20, 40, 50))
    assert shape.check(clutter, reference=photo_draw).status == "unsure"

