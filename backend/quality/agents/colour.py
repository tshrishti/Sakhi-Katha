"""White-balanced colour comparison in CIELAB using CIEDE2000."""
import math

import numpy as np

from ..schemas import ItemResult
from .vision import detect_card, grey_patch_rgb, image_rgb, rectify_plane


def _unsure(note):
    return ItemResult("colour", "unsure", 0.0, note, source="colour", measured=None)


def check(photo, target=None, region=None, threshold_delta_e=8.0):
    try:
        rgb = image_rgb(photo)
        if rgb is None:
            return _unsure("The photo could not be read; colour was not compared.")
        card = detect_card(rgb)
        if card is None:
            return _unsure("No colour reference patch was seen; colour was not compared.")
        rectified = rectify_plane(rgb, card)
        neutral = grey_patch_rgb(rectified) if rectified else None
        if neutral is None or np.any(neutral < 20):
            return _unsure("The grey reference patch was unclear; colour was not compared.")
        target_lab = _target_lab(target)
        if target_lab is None:
            return _unsure("No usable colour reference was provided; colour was not compared.")
        sample = _sample_region(rgb, region)
        if sample is None:
            return _unsure("The item could not be separated from the background; colour was not compared.")
        gains = np.clip(128.0 / neutral, 0.65, 1.55)
        corrected = np.clip(sample * gains, 0, 255)
        observed_lab = _rgb_to_lab(corrected)
        delta_e = delta_e_2000(observed_lab, target_lab)
        measured = {
            "delta_e_2000": round(delta_e, 2),
            "observed_lab": [round(x, 2) for x in observed_lab],
            "target_lab": [round(x, 2) for x in target_lab],
            "threshold_delta_e": float(threshold_delta_e),
        }
        status = "ok" if delta_e <= float(threshold_delta_e) else "attention"
        if delta_e <= 3:
            note = "The item's dominant colour is close to the reference."
        elif status == "ok":
            note = "The item's colour differs slightly from the reference."
        elif observed_lab[0] < target_lab[0]:
            note = "The item looks darker than the colour reference."
        elif observed_lab[0] > target_lab[0]:
            note = "The item looks lighter than the colour reference."
        else:
            note = "The item's colour differs from the reference."
        return ItemResult("colour", status, 0.82, note, region=region, source="colour", measured=measured)
    except Exception:
        return _unsure("The colour check could not be completed; colour was not compared.")


def _sample_region(rgb, region):
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        return None
    try:
        x, y, w, h = [float(v) for v in region]
    except (TypeError, ValueError):
        return None
    height, width = rgb.shape[:2]
    x0, y0 = int(np.clip(x, 0, 1) * width), int(np.clip(y, 0, 1) * height)
    x1, y1 = int(np.clip(x + w, 0, 1) * width), int(np.clip(y + h, 0, 1) * height)
    if x1 - x0 < 5 or y1 - y0 < 5:
        return None
    inset_x, inset_y = round((x1 - x0) * 0.2), round((y1 - y0) * 0.2)
    pixels = rgb[y0 + inset_y:y1 - inset_y, x0 + inset_x:x1 - inset_x]
    if pixels.size == 0:
        return None
    return np.median(pixels.reshape(-1, 3), axis=0)


def _target_lab(target):
    if isinstance(target, dict):
        if all(key in target for key in ("L", "a", "b")):
            try:
                values = tuple(float(target[key]) for key in ("L", "a", "b"))
                return values if all(math.isfinite(x) for x in values) else None
            except (TypeError, ValueError):
                return None
        target = target.get("hex") or target.get("colour") or target.get("color")
    if isinstance(target, str):
        value = target.strip().lstrip("#")
        if len(value) == 6:
            try:
                rgb = tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))
                return _rgb_to_lab(np.asarray(rgb, dtype=float))
            except ValueError:
                return None
    if isinstance(target, (list, tuple)) and len(target) == 3:
        try:
            return tuple(float(x) for x in target)
        except (TypeError, ValueError):
            return None
    return None


def _rgb_to_lab(rgb):
    values = np.asarray(rgb, dtype=float) / 255.0
    linear = np.where(values <= 0.04045, values / 12.92, ((values + 0.055) / 1.055) ** 2.4)
    matrix = np.array([[0.4124564, 0.3575761, 0.1804375],
                       [0.2126729, 0.7151522, 0.0721750],
                       [0.0193339, 0.1191920, 0.9503041]])
    xyz = matrix @ linear
    xyz /= np.array([0.95047, 1.0, 1.08883])
    delta = 6 / 29
    f = np.where(xyz > delta ** 3, np.cbrt(xyz), xyz / (3 * delta ** 2) + 4 / 29)
    return (116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2]))


def delta_e_2000(lab1, lab2):
    """CIEDE2000 difference, assuming the standard 2° observer and D65 reference."""
    l1, a1, b1 = [float(x) for x in lab1]
    l2, a2, b2 = [float(x) for x in lab2]
    c1, c2 = math.hypot(a1, b1), math.hypot(a2, b2)
    c_bar = (c1 + c2) / 2
    g = 0.5 * (1 - math.sqrt(c_bar ** 7 / (c_bar ** 7 + 25 ** 7)))
    ap1, ap2 = (1 + g) * a1, (1 + g) * a2
    cp1, cp2 = math.hypot(ap1, b1), math.hypot(ap2, b2)
    hp1, hp2 = math.degrees(math.atan2(b1, ap1)) % 360, math.degrees(math.atan2(b2, ap2)) % 360
    dl = l2 - l1
    dc = cp2 - cp1
    dh_angle = hp2 - hp1
    if cp1 * cp2 == 0:
        dh_angle = 0
    elif dh_angle > 180:
        dh_angle -= 360
    elif dh_angle < -180:
        dh_angle += 360
    dh = 2 * math.sqrt(cp1 * cp2) * math.sin(math.radians(dh_angle / 2))
    l_bar = (l1 + l2) / 2
    cp_bar = (cp1 + cp2) / 2
    if cp1 * cp2 == 0:
        hp_bar = hp1 + hp2
    elif abs(hp1 - hp2) <= 180:
        hp_bar = (hp1 + hp2) / 2
    elif hp1 + hp2 < 360:
        hp_bar = (hp1 + hp2 + 360) / 2
    else:
        hp_bar = (hp1 + hp2 - 360) / 2
    t = (1 - 0.17 * math.cos(math.radians(hp_bar - 30))
         + 0.24 * math.cos(math.radians(2 * hp_bar))
         + 0.32 * math.cos(math.radians(3 * hp_bar + 6))
         - 0.20 * math.cos(math.radians(4 * hp_bar - 63)))
    sl = 1 + 0.015 * (l_bar - 50) ** 2 / math.sqrt(20 + (l_bar - 50) ** 2)
    sc = 1 + 0.045 * cp_bar
    sh = 1 + 0.015 * cp_bar * t
    dt = 30 * math.exp(-((hp_bar - 275) / 25) ** 2)
    rc = 2 * math.sqrt(cp_bar ** 7 / (cp_bar ** 7 + 25 ** 7))
    rt = -rc * math.sin(math.radians(2 * dt))
    return math.sqrt((dl / sl) ** 2 + (dc / sc) ** 2 + (dh / sh) ** 2 + rt * (dc / sc) * (dh / sh))
