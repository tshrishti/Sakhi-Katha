"""Printable A5 measuring card and its ArUco fiducials."""
import io

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

PAGE_WIDTH_MM = 210.0
PAGE_HEIGHT_MM = 148.0
MARKER_SIZE_MM = 25.0
MARKER_POSITIONS_MM = {
    10: (8.0, 8.0),
    11: (PAGE_WIDTH_MM - 8.0 - MARKER_SIZE_MM, 8.0),
    12: (PAGE_WIDTH_MM - 8.0 - MARKER_SIZE_MM, PAGE_HEIGHT_MM - 8.0 - MARKER_SIZE_MM),
    13: (8.0, PAGE_HEIGHT_MM - 8.0 - MARKER_SIZE_MM),
}
CARD_RENDER_PX_PER_MM = 10
CARD_MARKER_IDS = tuple(MARKER_POSITIONS_MM)
GREY_PATCH_MM = (108.0, 10.0, 126.0, 28.0)
WHITE_PATCH_MM = (84.0, 10.0, 102.0, 28.0)


def _aruco_dictionary():
    if not hasattr(cv2, "aruco"):
        raise RuntimeError("OpenCV ArUco support is required to generate the measuring card")
    return cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)


def render_card(scale=CARD_RENDER_PX_PER_MM):
    """Render the printable card as an RGB PIL image at the requested px/mm."""
    scale = max(1.0, float(scale))
    image = Image.new("RGB", (round(PAGE_WIDTH_MM * scale), round(PAGE_HEIGHT_MM * scale)), "white")
    draw = ImageDraw.Draw(image)
    for marker_id, (x_mm, y_mm) in MARKER_POSITIONS_MM.items():
        marker_size = round(MARKER_SIZE_MM * scale)
        if hasattr(cv2.aruco, "generateImageMarker"):
            marker = cv2.aruco.generateImageMarker(_aruco_dictionary(), marker_id, marker_size)
        else:
            marker = cv2.aruco.drawMarker(_aruco_dictionary(), marker_id, marker_size)
        marker_image = Image.fromarray(marker).convert("RGB")
        image.paste(marker_image, (round(x_mm * scale), round(y_mm * scale)))
    draw.rectangle((round(WHITE_PATCH_MM[0] * scale), round(WHITE_PATCH_MM[1] * scale),
                    round(WHITE_PATCH_MM[2] * scale), round(WHITE_PATCH_MM[3] * scale)), fill=(245, 245, 245),
                   outline=(30, 30, 30), width=max(1, round(scale / 3)))
    draw.rectangle((round(GREY_PATCH_MM[0] * scale), round(GREY_PATCH_MM[1] * scale),
                    round(GREY_PATCH_MM[2] * scale), round(GREY_PATCH_MM[3] * scale)), fill=(128, 128, 128),
                   outline=(30, 30, 30), width=max(1, round(scale / 3)))
    try:
        font = ImageFont.load_default(size=round(4.0 * scale))
    except TypeError:
        font = ImageFont.load_default()
    draw.text((round(8 * scale), round(94 * scale)), "50 mm check line", fill=(0, 0, 0), font=font)
    draw.rectangle((round(8 * scale), round(91 * scale), round(58 * scale), round(92 * scale)), fill=(0, 0, 0))
    draw.text((round(8 * scale), round(100 * scale)), "A5 - print at 100% / actual size (no fit-to-page)", fill=(0, 0, 0), font=font)
    draw.text((round(8 * scale), round(106 * scale)), "Place beside item; photograph from above. Keep markers visible.", fill=(0, 0, 0), font=font)
    return image


def printable_pdf():
    """Return a single-page A5 PDF at physical size."""
    output = io.BytesIO()
    render_card(300.0 / 25.4).save(output, format="PDF", resolution=300.0)
    return output.getvalue()


def marker_world_corners(marker_id):
    """Expected marker corners in millimetres, in OpenCV's TL, TR, BR, BL order."""
    x, y = MARKER_POSITIONS_MM[marker_id]
    size = MARKER_SIZE_MM
    return np.array([[x, y], [x + size, y], [x + size, y + size], [x, y + size]], dtype=np.float32)
