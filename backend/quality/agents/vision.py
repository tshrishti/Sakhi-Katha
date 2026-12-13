"""Shared image decoding, ArUco card rectification, and simple segmentation."""
import base64
import io

import cv2
import numpy as np
from PIL import Image

from ..measuring_card import (
    CARD_MARKER_IDS,
    GREY_PATCH_MM,
    MARKER_POSITIONS_MM,
    MARKER_SIZE_MM,
    PAGE_HEIGHT_MM,
    PAGE_WIDTH_MM,
    WHITE_PATCH_MM,
    marker_world_corners,
)

PX_PER_MM = 4


def image_rgb(photo):
    if isinstance(photo, dict):
        photo = photo.get("bytes") or photo.get("data_url")
    if isinstance(photo, Image.Image):
        return np.asarray(photo.convert("RGB"))
    if isinstance(photo, str) and photo.startswith("data:") and "," in photo:
        try:
            photo = base64.b64decode(photo.split(",", 1)[1], validate=True)
        except Exception:
            return None
    try:
        if isinstance(photo, (bytes, bytearray, memoryview)):
            return np.asarray(Image.open(io.BytesIO(bytes(photo))).convert("RGB"))
        array = np.asarray(photo)
        if array.ndim == 3 and array.shape[2] >= 3:
            return array[:, :, :3].astype(np.uint8)
    except Exception:
        return None
    return None


def detect_card(rgb):
    """Return image-to-card-plane homography only when all four known markers are found."""
    if rgb is None or not hasattr(cv2, "aruco"):
        return None
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    aruco = cv2.aruco
    dictionary = aruco.getPredefinedDictionary(aruco.DICT_4X4_50)
    if hasattr(aruco, "DetectorParameters"):
        params = aruco.DetectorParameters()
        detector = aruco.ArucoDetector(dictionary, params)
        corners, ids, _ = detector.detectMarkers(gray)
    else:
        params = aruco.DetectorParameters_create()
        corners, ids, _ = aruco.detectMarkers(gray, dictionary, parameters=params)
    if ids is None:
        return None
    found = {int(marker_id): corner.reshape(4, 2) for marker_id, corner in zip(ids.flatten(), corners)
             if int(marker_id) in CARD_MARKER_IDS}
    if any(marker_id not in found for marker_id in CARD_MARKER_IDS):
        return None
    src, dst, edge_sizes = [], [], []
    for marker_id in CARD_MARKER_IDS:
        src.extend(found[marker_id])
        dst.extend(marker_world_corners(marker_id))
        edge_sizes.extend(np.linalg.norm(np.roll(found[marker_id], -1, axis=0) - found[marker_id], axis=1))
    homography, inliers = cv2.findHomography(np.asarray(src, dtype=np.float32), np.asarray(dst, dtype=np.float32), cv2.RANSAC)
    if homography is None or (inliers is not None and int(inliers.sum()) < 8):
        return None
    edge_sizes = np.asarray(edge_sizes, dtype=float)
    edge_cv = float(edge_sizes.std() / max(edge_sizes.mean(), 1))
    return {"homography": homography, "edge_cv": edge_cv}


def rectify_plane(rgb, card):
    """Warp the photographed plane to an expanded, metric-aligned canvas."""
    h, w = rgb.shape[:2]
    corners = np.array([[[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]]], dtype=np.float32)
    plane = cv2.perspectiveTransform(corners, card["homography"])[0]
    low, high = plane.min(axis=0), plane.max(axis=0)
    if not np.all(np.isfinite(low)) or not np.all(np.isfinite(high)) or np.max(high - low) > 4000:
        return None
    pad_mm = 10.0
    low -= pad_mm
    high += pad_mm
    width = int(np.ceil((high[0] - low[0]) * PX_PER_MM))
    height = int(np.ceil((high[1] - low[1]) * PX_PER_MM))
    if width < 100 or height < 100 or width > 6000 or height > 6000 or width * height > 16_000_000:
        return None
    offset = np.array([[PX_PER_MM, 0, -low[0] * PX_PER_MM],
                       [0, PX_PER_MM, -low[1] * PX_PER_MM],
                       [0, 0, 1]], dtype=np.float64)
    transform = offset @ card["homography"]
    warped = cv2.warpPerspective(rgb, transform, (width, height), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    valid = cv2.warpPerspective(np.full((h, w), 255, dtype=np.uint8), transform, (width, height),
                                flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return {"image": warped, "valid": valid, "transform": transform, "origin_mm": low, "scale": PX_PER_MM}


def card_page_mask(rectified):
    """Boolean mask covering the printed page in the rectified photo."""
    image = rectified["image"]
    ox, oy = rectified["origin_mm"]
    x0 = int(round((-ox) * PX_PER_MM))
    y0 = int(round((-oy) * PX_PER_MM))
    x1 = int(round((PAGE_WIDTH_MM - ox) * PX_PER_MM))
    y1 = int(round((PAGE_HEIGHT_MM - oy) * PX_PER_MM))
    mask = np.zeros(image.shape[:2], dtype=np.uint8)
    cv2.rectangle(mask, (max(0, x0), max(0, y0)), (min(image.shape[1] - 1, x1), min(image.shape[0] - 1, y1)), 255, -1)
    return mask


def segment_outside_card(rgb, rectified):
    """Segment a high-contrast item beside the card on a plain background."""
    scene = rectified["image"]
    page = card_page_mask(rectified)
    lab = cv2.cvtColor(scene, cv2.COLOR_RGB2LAB).astype(np.float32)
    valid = rectified["valid"] > 0
    valid[page > 0] = False
    background_pixels = lab[valid]
    if len(background_pixels) < 10:
        return None
    background = np.median(background_pixels, axis=0)
    distance = np.linalg.norm(lab - background, axis=2)
    mask = ((distance > 16) & valid).astype(np.uint8) * 255
    mask[page > 0] = 0
    kernel = np.ones((5, 5), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    scene_area = scene.shape[0] * scene.shape[1]
    contours = sorted(contours, key=cv2.contourArea, reverse=True)
    contour = contours[0]
    area = cv2.contourArea(contour)
    if area < max(500, scene_area * 0.002) or area > scene_area * 0.8:
        return None
    if len(contours) > 1 and cv2.contourArea(contours[1]) > area * 0.25:
        return None
    x, y, w, h = cv2.boundingRect(contour)
    if x <= 1 or y <= 1 or x + w >= scene.shape[1] - 1 or y + h >= scene.shape[0] - 1:
        return None
    return contour


def segment_on_card(rectified):
    """Find a non-paper item on the card's clear central area."""
    scene = rectified["image"]
    page = card_page_mask(rectified)
    lab = cv2.cvtColor(scene, cv2.COLOR_RGB2LAB).astype(np.float32)
    ox, oy = rectified["origin_mm"]
    x0, y0 = round((38 - ox) * PX_PER_MM), round((30 - oy) * PX_PER_MM)
    x1, y1 = round((172 - ox) * PX_PER_MM), round((88 - oy) * PX_PER_MM)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(scene.shape[1], x1), min(scene.shape[0], y1)
    sample = lab[y0:y1, x0:x1]
    if sample.size < 30:
        return None
    background = np.median(sample.reshape(-1, 3), axis=0)
    distance = np.linalg.norm(lab - background, axis=2)
    mask = ((distance > 20) & (page > 0)).astype(np.uint8) * 255

    def exclude(x, y, width, height):
        ax, ay = round((x - ox) * PX_PER_MM), round((y - oy) * PX_PER_MM)
        bx, by = round((x + width - ox) * PX_PER_MM), round((y + height - oy) * PX_PER_MM)
        ax, ay = max(0, ax), max(0, ay)
        bx, by = min(scene.shape[1], bx), min(scene.shape[0], by)
        if ax < bx and ay < by:
            mask[ay:by, ax:bx] = 0

    for x, y in MARKER_POSITIONS_MM.values():
        exclude(x - 1, y - 1, MARKER_SIZE_MM + 2, MARKER_SIZE_MM + 2)
    for patch in (GREY_PATCH_MM, WHITE_PATCH_MM):
        exclude(patch[0] - 1, patch[1] - 1, patch[2] - patch[0] + 2, patch[3] - patch[1] + 2)
    exclude(6, 90, 190, 22)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = [contour for contour in contours if cv2.contourArea(contour) >= 500]
    if not candidates:
        return None
    candidates.sort(key=cv2.contourArea, reverse=True)
    contour = candidates[0]
    area = cv2.contourArea(contour)
    if area > np.count_nonzero(page) * 0.6:
        return None
    if len(candidates) > 1 and cv2.contourArea(candidates[1]) > area * 0.25:
        return None
    return contour


def original_region(contour, rectified, rgb):
    points = contour.reshape(-1, 1, 2).astype(np.float32)
    inverse = np.linalg.inv(rectified["transform"])
    mapped = cv2.perspectiveTransform(points, inverse).reshape(-1, 2)
    h, w = rgb.shape[:2]
    x0, y0 = mapped.min(axis=0)
    x1, y1 = mapped.max(axis=0)
    return [float(np.clip(x0 / w, 0, 1)), float(np.clip(y0 / h, 0, 1)),
            float(np.clip((x1 - x0) / w, 0, 1)), float(np.clip((y1 - y0) / h, 0, 1))]


def grey_patch_rgb(rectified):
    image = rectified["image"]
    ox, oy = rectified["origin_mm"]
    x0, y0, x1, y1 = GREY_PATCH_MM
    inset = 3.0
    bounds = (round((x0 + inset - ox) * PX_PER_MM), round((y0 + inset - oy) * PX_PER_MM),
              round((x1 - inset - ox) * PX_PER_MM), round((y1 - inset - oy) * PX_PER_MM))
    xa, ya, xb, yb = bounds
    if xa < 0 or ya < 0 or xb > image.shape[1] or yb > image.shape[0] or xa >= xb or ya >= yb:
        return None
    patch = image[ya:yb, xa:xb]
    if patch.size == 0:
        return None
    return np.median(patch.reshape(-1, 3), axis=0)


def segmentation_from_image(rgb):
    """Segment a single high-contrast object from a uniform background for shape checks."""
    if rgb is None or rgb.shape[0] < 16 or rgb.shape[1] < 16:
        return None
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    border = np.concatenate((lab[0], lab[-1], lab[:, 0], lab[:, -1]), axis=0)
    background = np.median(border, axis=0)
    mask = (np.linalg.norm(lab - background, axis=2) > 16).astype(np.uint8) * 255
    kernel = np.ones((3, 3), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(contour)
    if area < rgb.shape[0] * rgb.shape[1] * 0.005 or area > rgb.shape[0] * rgb.shape[1] * 0.85:
        return None
    x, y, w, h = cv2.boundingRect(contour)
    if x <= 0 or y <= 0 or x + w >= rgb.shape[1] - 1 or y + h >= rgb.shape[0] - 1:
        return None
    return mask
