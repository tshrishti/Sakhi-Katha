"""Privacy-preserving image intake. No database or network access."""
import base64, hashlib, io, os
from PIL import Image, ImageFilter, ImageOps

def decode_image(photo):
    if not isinstance(photo, str) or "," not in photo:
        return None
    head, b64 = photo.split(",", 1)
    mime = head[5:].split(";", 1)[0].lower() if head.startswith("data:") else ""
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return None
    if len(raw) > 12_000_000:
        return None
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
        return im, mime
    except Exception:
        return None

def _blur_faces(im):
    if os.getenv("QUALITY_FACE_BLUR", "1") != "1":
        return im, False, False
    try:
        import cv2
        import numpy as np
        rgb = np.array(im.convert("RGB"))
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        cascade_path = os.path.join(os.path.dirname(cv2.__file__), "data", "haarcascade_frontalface_default.xml")
        detector = cv2.CascadeClassifier(cascade_path)
        faces = detector.detectMultiScale(gray, 1.1, 5, minSize=(24, 24))
        if len(faces):
            for x, y, w, h in faces:
                if w * h / max(1, rgb.shape[0] * rgb.shape[1]) > 0.30:
                    return im, False, True
                face = im.crop((x, y, x + w, y + h)).filter(ImageFilter.GaussianBlur(radius=max(8, int(min(w, h) * 0.12))))
                im.paste(face, (x, y))
            return im, True, False
    except Exception:
        pass
    return im, False, False

def prepare(photo):
    decoded = decode_image(photo)
    if decoded is None:
        return None
    im, declared_mime = decoded
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    im, faces_blurred, face_too_large = _blur_faces(im)
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=82, optimize=True)
    raw = out.getvalue()
    return {
        "mime": "image/jpeg",
        "width": im.width,
        "height": im.height,
        "bytes": raw,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "exif_stripped": True,
        "faces_blurred": faces_blurred,
        "face_too_large": face_too_large,
        "data_url": "data:image/jpeg;base64," + base64.b64encode(raw).decode(),
    }
