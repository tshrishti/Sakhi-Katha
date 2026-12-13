import io
from PIL import Image

from quality.intake import prepare
from quality.photo_qa import check as photo_qa
from quality.judge import judge
from quality.schemas import ItemResult


def data_url(im):
    import base64
    out = io.BytesIO()
    im.save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def test_intake_strips_metadata_resizes_and_hashes():
    im = Image.new("RGB", (1800, 900), (180, 180, 180))
    prepared = prepare(data_url(im))
    assert prepared
    assert prepared["width"] == 1280 and prepared["height"] == 640
    assert prepared["exif_stripped"] is True
    assert prepared["sha256"]
    assert not Image.open(io.BytesIO(prepared["bytes"])).getexif().get(34853)


def test_photo_qa_dark_blurry_and_normal_images():
    dark = prepare(data_url(Image.new("RGB", (400, 400), (20, 20, 20))))
    assert photo_qa(dark)["retake"] is True
    flat = prepare(data_url(Image.new("RGB", (400, 400), (128, 128, 128))))
    assert photo_qa(flat)["reason"] in ("Photo is blurry.", "Photo is too small.")
    normal = Image.new("RGB", (400, 400), (220, 220, 220))
    pixels = normal.load()
    for y in range(400):
        for x in range(400):
            if (x // 20 + y // 20) % 2:
                pixels[x, y] = (80, 80, 80)
    normal = prepare(data_url(normal))
    assert photo_qa(normal)["retake"] is False


def test_judge_is_deterministic_and_never_fails():
    attention = [ItemResult("stitching", "attention", 0.8, "Uneven seam", source="defect")]
    assert judge(attention)["recommendation"] == "needs_attention"
    ok = [ItemResult("stitching", "ok", 0.9, "Even seam", source="defect")]
    assert judge(ok)["recommendation"] == "looks_ok"
    unsure = [ItemResult("stitching", "unsure", 0.4, "Cannot tell", source="defect")]
    assert judge(unsure)["recommendation"] == "unsure"
