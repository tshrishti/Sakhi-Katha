"""Silhouette comparison for a clearly segmented item and a supplied outline."""
import cv2
import numpy as np

from ..schemas import ItemResult
from .vision import image_rgb, segmentation_from_image


def _unsure(note):
    return ItemResult("shape", "unsure", 0.0, note, source="shape", measured=None)


def check(photo, reference=None, item_mask=None, reference_mask=None, threshold=0.15):
    try:
        rgb = image_rgb(photo)
        if rgb is None:
            return _unsure("The photo could not be read; shape was not compared.")
        expected = _reference_mask(reference_mask if reference_mask is not None else reference)
        if expected is None:
            return _unsure("No reference outline was provided; shape was not compared.")
        actual = _binary_mask(item_mask) if item_mask is not None else segmentation_from_image(rgb)
        if actual is None:
            return _unsure("The item silhouette is unclear against the background.")
        contours, _ = cv2.findContours(actual, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contours = sorted(contours, key=cv2.contourArea, reverse=True)
        if not contours or cv2.contourArea(contours[0]) < 10:
            return _unsure("The item silhouette is too small to compare.")
        if len(contours) > 1 and cv2.contourArea(contours[1]) > cv2.contourArea(contours[0]) * 0.18:
            return _unsure("The background has several large regions; the item silhouette is unclear.")
        ref_contours, _ = cv2.findContours(expected, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        ref_contour = max(ref_contours, key=cv2.contourArea) if ref_contours else None
        if ref_contour is None or cv2.contourArea(ref_contour) < 10:
            return _unsure("The reference outline is unclear; shape was not compared.")
        shape_distance = float(cv2.matchShapes(contours[0], ref_contour, cv2.CONTOURS_MATCH_I1, 0.0))
        actual_ratio = _aspect_ratio(contours[0])
        target_ratio = _aspect_ratio(ref_contour)
        ratio_error = abs(actual_ratio - target_ratio) / max(target_ratio, 1e-6)
        status = "attention" if shape_distance > float(threshold) or ratio_error > 0.2 else "ok"
        measured = {
            "match_shapes_i1": round(shape_distance, 4),
            "aspect_ratio": round(actual_ratio, 3),
            "reference_aspect_ratio": round(target_ratio, 3),
            "aspect_deviation_pct": round(ratio_error * 100, 1),
            "threshold": float(threshold),
        }
        note = ("The item's outline differs from the reference; please check its shape."
                if status == "attention" else "The item's outline is close to the reference.")
        x, y, w, h = cv2.boundingRect(contours[0])
        region = [x / rgb.shape[1], y / rgb.shape[0], w / rgb.shape[1], h / rgb.shape[0]]
        confidence = float(np.clip(0.9 - min(shape_distance, 1.0) * 0.5 - min(ratio_error, 1.0) * 0.2, 0.5, 0.9))
        return ItemResult("shape", status, round(confidence, 2), note, region=region, source="shape", measured=measured)
    except Exception:
        return _unsure("The shape check could not be completed; please compare the item with its reference.")


def _binary_mask(value):
    if value is None:
        return None
    try:
        array = np.asarray(value)
        if array.ndim == 3:
            array = cv2.cvtColor(array[:, :, :3].astype(np.uint8), cv2.COLOR_RGB2GRAY)
        if array.ndim != 2 or array.size == 0:
            return None
        mask = (array > 0).astype(np.uint8) * 255
        return mask if np.count_nonzero(mask) else None
    except Exception:
        return None


def _reference_mask(value):
    if value is None:
        return None
    if isinstance(value, dict):
        points = value.get("outline")
        if points is None:
            return None
        try:
            points = np.asarray(points, dtype=np.float32)
            if points.ndim != 2 or points.shape[1] != 2 or len(points) < 3:
                return None
            if np.max(np.abs(points)) <= 1:
                points *= 255
            mask = np.zeros((256, 256), dtype=np.uint8)
            cv2.fillPoly(mask, [np.round(points).astype(np.int32)], 255)
            return mask
        except Exception:
            return None
    if isinstance(value, (bytes, bytearray, memoryview)) or hasattr(value, "convert"):
        rgb = image_rgb(value)
        return segmentation_from_image(rgb)
    if isinstance(value, np.ndarray) and value.ndim == 3:
        return segmentation_from_image(image_rgb(value))
    try:
        points = np.asarray(value, dtype=np.float32)
        if points.ndim == 2 and points.shape[1] == 2 and points.shape[0] >= 3 and np.max(np.abs(points)) <= 1:
            points *= 255
            mask = np.zeros((256, 256), dtype=np.uint8)
            cv2.fillPoly(mask, [np.round(points).astype(np.int32)], 255)
            return mask
    except Exception:
        pass
    return _binary_mask(value)


def _aspect_ratio(contour):
    _, _, width, height = cv2.boundingRect(contour)
    return max(width, height) / max(1, min(width, height))
