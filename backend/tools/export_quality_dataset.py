"""Export explicitly consented, face-blurred quality examples for offline research."""
import argparse
import io
import json
import os
import re
import sys
import uuid
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _read_image(storage_key, storage_root):
    path = Path(storage_key)
    root = Path(storage_root).resolve()
    if not path.is_absolute():
        candidate = path.resolve()
        try:
            candidate.relative_to(root)
            path = candidate
        except ValueError:
            path = (root / path).resolve()
    else:
        path = path.resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    try:
        output = io.BytesIO()
        with Image.open(path) as image:
            image.load()
            if image.format != "JPEG" or image.getexif() or image.width * image.height > 16_000_000:
                return None
            image.convert("RGB").save(output, format="JPEG", quality=95, optimize=True)
        return output.getvalue()
    except Exception:
        return None


def export_records(records, output_dir, storage_root="quality-storage"):
    """Write anonymised JPEGs and coded labels; input rows are (image, labels)."""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    images_dir = output / "images"
    images_dir.mkdir(exist_ok=True)
    manifest_path = output / "labels.jsonl"
    if manifest_path.exists() or any(images_dir.iterdir()):
        raise FileExistsError("dataset export output must be empty")
    exported = skipped = 0
    with manifest_path.open("w", encoding="utf-8", newline="\n") as manifest:
        for image, labels in records:
            if not getattr(image, "consent_ok", False) or not getattr(image, "faces_blurred", False):
                skipped += 1
                continue
            data = _read_image(getattr(image, "storage_key", ""), storage_root)
            if not data:
                skipped += 1
                continue
            rows = []
            for label in labels:
                verdict = getattr(label, "human_verdict", None)
                if verdict not in ("ok", "defect"):
                    continue
                item = str(getattr(label, "item", ""))
                if not re.fullmatch(r"c\d{1,2}", item):
                    continue
                ai_status = getattr(label, "ai_status", None)
                confidence = getattr(label, "ai_confidence", None)
                if ai_status not in ("ok", "defect", "attention", "unsure"):
                    ai_status = "unsure"
                try:
                    confidence = max(0.0, min(1.0, float(confidence))) if confidence is not None else None
                except (TypeError, ValueError):
                    confidence = None
                rows.append({
                    "item": item,
                    "ai_status": ai_status,
                    "ai_confidence": confidence,
                    "human_verdict": verdict,
                })
            if not rows:
                skipped += 1
                continue
            asset_id = uuid.uuid4().hex
            (images_dir / (asset_id + ".jpg")).write_bytes(data)
            manifest.write(json.dumps({"asset_id": asset_id, "image": f"images/{asset_id}.jpg",
                                       "labels": rows}, ensure_ascii=False) + "\n")
            exported += 1
    return {"exported_images": exported, "skipped_images": skipped, "manifest": str(manifest_path)}


def consented_rows(session):
    import db

    labels = session.query(db.QualityLabel).all()
    by_sample = {}
    for label in labels:
        by_sample.setdefault(label.sample_id, []).append(label)
    samples = session.query(db.QualitySample).filter(db.QualitySample.image_id.isnot(None)).all()
    images = {image.id: image for image in session.query(db.QualityImage).all()}
    seen = set()
    rows = []
    for sample in samples:
        image = images.get(sample.image_id)
        if not image or image.id in seen:
            continue
        seen.add(image.id)
        rows.append((image, by_sample.get(sample.id, [])))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="New or empty private output directory")
    parser.add_argument("--confirm-consent", action="store_true",
                        help="Confirm group/member consent was collected and approved for export")
    args = parser.parse_args(argv)
    if os.getenv("QUALITY_DATASET_EXPORT_ENABLED", "").lower() not in ("1", "true", "yes"):
        parser.error("set QUALITY_DATASET_EXPORT_ENABLED=1 after consent review")
    if not args.confirm_consent:
        parser.error("pass --confirm-consent only after confirming the applicable consent")
    import db

    with db.S() as session:
        result = export_records(consented_rows(session), args.output)
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    main()
