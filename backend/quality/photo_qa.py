"""Cheap local photo usability checks."""
import io
import numpy as np
from PIL import Image

def check(prepared):
    if not prepared:
        return {"retake": True, "reason": "Photo could not be read.", "tip": "Send a clear JPG or PNG photo."}
    if prepared.get("face_too_large"):
        return {"retake": True, "reason": "The face takes up too much of the photo.", "tip": "Show only the piece and send again."}
    im = Image.open(io.BytesIO(prepared["bytes"])).convert("L")
    w, h = im.size
    arr = np.asarray(im, dtype=np.float32)
    if w < 320 or h < 320:
        return {"retake": True, "reason": "Photo is too small.", "tip": "Move closer and send a larger photo."}
    mean = float(arr.mean())
    p01, p99 = np.percentile(arr, [1, 99])
    if mean < 45:
        return {"retake": True, "reason": "Too dark.", "tip": "Move near a window and send again."}
    if p99 > 250 and p99 - p01 < 20:
        return {"retake": True, "reason": "Too bright.", "tip": "Avoid harsh light and send again."}
    gy, gx = np.gradient(arr)
    variance = float(np.var(gx * gx + gy * gy))
    if variance < 35:
        return {"retake": True, "reason": "Photo is blurry.", "tip": "Hold the phone steady and send again."}
    return {"retake": False, "reason": "", "tip": ""}
