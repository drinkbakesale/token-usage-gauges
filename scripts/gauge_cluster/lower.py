"""The deeper panel with the lower row: two bar gauges (FABLE, ASTRA) and the ECO and BOOST toggles.

The base is the picture that shows that row. The five cleaned dial faces are laid over its
dials, and what the live page draws (pointers, lever positions) or must not show
("% LEFT", "GPT") is taken out of it. All coordinates are in that 2004x785 picture.
"""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

SIZE = (2004, 785)

# anchors: (percent left, x of its tick). span: the pointer's top and bottom. counter: odometer window.
# donor: how far to the side the other gauge shows the same stretch of scale without a pointer.
BARS = [
    {"id": "fable", "label": "Fable left", "anchors": [(0, 369.0), (25, 457.7), (50, 553.7), (75, 652.7), (100, 754.7)],
     "drawn": 652.7, "donor": 886.6, "span": [533, 569], "counter": [540, 573, 638, 596], "left": [668, 486, 754, 508]},
    {"id": "astra", "label": "Astra left", "anchors": [(0, 1243.7), (25, 1342.7), (50, 1439.7), (75, 1539.3), (100, 1633.0)],
     "drawn": 1342.7, "donor": -885.0, "span": [533, 569], "counter": [1432, 573, 1529, 596], "left": [1557, 486, 1633, 508]},
]
# "GPT ASTRA": the whole title, where ASTRA starts, and how far it moves to sit centred.
TITLE, ASTRA_FROM, ASTRA_MOVE = (1368, 482, 1510, 512), 1427, -28
# Each switch: the centre of its nut and the drawn lever (from, to, radius).
SWITCHES = {"eco": {"nut": (908.8, 563.8), "lever": ((908.5, 504), (908.5, 556), 15)},
            "boost": {"nut": (1089.5, 561.0), "lever": ((1091, 566), (1098, 600), 16)}}
NUT = (42, 42)
# The name plates sit this much lower, clear of a lowered lever.
PLATES, PLATE_DROP = [(842, 603, 976, 643), (1027, 603, 1161, 643)], 14
REACH = (44, 76, 44, 58)  # a switch sprite's box around its nut: left, up, right, down
DRAWN = {"up": "eco", "down": "boost"}  # which drawn switch shows which position


def paste(picture: np.ndarray, patch: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    weight = alpha.astype(np.float32)[..., None]
    return np.round(patch * weight + picture * (1 - weight)).astype(np.uint8)


def shifted(picture: np.ndarray, dx: float, dy: float = 0) -> np.ndarray:
    """The picture seen from (dx, dy) away, to borrow a clean patch from there."""
    return cv2.warpAffine(picture, np.float32([[1, 0, -dx], [0, 1, -dy]]), SIZE, borderMode=cv2.BORDER_REPLICATE)


def switch_mask(name: str) -> np.ndarray:
    """Where the drawn switch is: its nut and its lever."""
    spec = SWITCHES[name]
    mask = np.zeros(SIZE[::-1], np.uint8)
    cv2.ellipse(mask, tuple(map(round, spec["nut"])), NUT, 0, 0, 360, 255, -1)
    start, end, radius = spec["lever"]
    cv2.line(mask, tuple(map(round, start)), tuple(map(round, end)), 255, 2 * radius)
    return cv2.GaussianBlur(mask, (0, 0), 0.8)


def sprites(picture: np.ndarray) -> dict:
    """{(switch, position): (RGBA, box)}: each position is cut from the switch drawn that way."""
    out = {}
    left, up, right, down = REACH
    for position, source in DRAWN.items():
        x, y = map(round, SWITCHES[source]["nut"])
        cut = np.dstack([picture, switch_mask(source)])[y - up:y + down, x - left:x + right]
        for name, spec in SWITCHES.items():
            nx, ny = map(round, spec["nut"])
            out[name, position] = (cut, [nx - left, ny - up, left + right, up + down])
    return out


def clean(picture: np.ndarray) -> np.ndarray:
    """Remove the drawn pointers, the percentages, "GPT" and the parts of each lever outside its nut."""
    out = picture.copy()
    pale = cv2.cvtColor(picture, cv2.COLOR_RGB2GRAY) > 62
    grow = np.ones((3, 3), np.uint8)

    def lettering(box):
        where = np.zeros(pale.shape, bool)
        where[box[1]:box[3], box[0]:box[2]] = True
        return cv2.dilate((pale & where).astype(np.uint8) * 255, grow, iterations=2)

    for bar in BARS:
        # The other bar gauge shows the same tick and figure with no pointer across them.
        x, y = round(bar["drawn"]), bar["span"][1]
        patch = np.zeros(pale.shape, np.float32)
        patch[505:y + 3, x - 24:x + 25] = 1
        out = paste(out, shifted(picture, bar["donor"]), cv2.GaussianBlur(patch, (0, 0), 2))
        out = cv2.inpaint(out, lettering(bar["left"]), 4, cv2.INPAINT_TELEA)
    title = lettering(TITLE)
    word = np.where(np.arange(SIZE[0]) >= ASTRA_FROM, title, 0).astype(np.uint8)
    moved = shifted(picture, -ASTRA_MOVE)
    out = cv2.inpaint(out, title, 4, cv2.INPAINT_TELEA)
    out = paste(out, moved, shifted(word, -ASTRA_MOVE) / 255)

    def beyond(name):
        nut = np.zeros(pale.shape, np.uint8)
        cv2.ellipse(nut, tuple(map(round, SWITCHES[name]["nut"])), NUT, 0, 0, 360, 255, -1)
        lever = cv2.dilate(switch_mask(name), np.ones((7, 7), np.uint8))
        return cv2.GaussianBlur(np.where(nut > 0, 0, lever).astype(np.uint8), (0, 0), 1.5) / 255

    out = paste(out, shifted(out, -54), beyond("eco"))  # plain veneer to its left
    across = SWITCHES["eco"]["nut"][0] - SWITCHES["boost"]["nut"][0]
    out = paste(out, shifted(out, across, 2), beyond("boost"))  # the same spot by the ECO plate
    return lower_plates(reletter(out))


FONT = "/System/Library/Fonts/Supplemental/DIN Condensed Bold.ttf"
# BOOST's lettering box; the drawn lever hid the tops of its letters, so the word is set again.
WORD = (1056, 610, 1134, 637)


def reletter(picture: np.ndarray) -> np.ndarray:
    """A clean BOOST plate: the word lifted off and printed again."""
    x0, y0, x1, y1 = WORD
    hole = np.zeros(picture.shape[:2], np.uint8)
    hole[y0:y1, x0:x1] = 255
    out = cv2.inpaint(picture, hole, 5, cv2.INPAINT_TELEA)
    big, cap, spacing = 4, 17, 2.0
    top, bottom = ImageFont.truetype(FONT, 100).getbbox("H")[1::2]
    font = ImageFont.truetype(FONT, round(100 * cap * big / (bottom - top)))
    layer = Image.new("L", ((x1 - x0) * big, (y1 - y0) * big), 0)
    draw = ImageDraw.Draw(layer)
    widths = [font.getlength(letter) for letter in "BOOST"]
    left = ((x1 - x0) * big - sum(widths) - 4 * spacing * big) / 2
    for letter, width in zip("BOOST", widths):
        draw.text((left, (y1 - y0) * big / 2), letter, font=font, fill=255, anchor="lm")
        left += width + spacing * big
    ink = np.zeros(picture.shape[:2], np.float32)
    ink[y0:y1, x0:x1] = np.asarray(layer.resize((x1 - x0, y1 - y0), Image.LANCZOS), np.float32) / 255
    return paste(out, np.full_like(out, (38, 30, 24)), ink)


def lower_plates(picture: np.ndarray) -> np.ndarray:
    """Move both name plates down, over veneer taken from between them."""
    out = picture.copy()
    for x0, y0, x1, y1 in PLATES:
        hole = np.zeros(out.shape[:2], np.uint8)
        cv2.rectangle(hole, (x0, y0), (x1, y1 + 2), 255, -1)
        filled = cv2.inpaint(picture, hole, 6, cv2.INPAINT_TELEA)
        grain = picture.astype(np.float32) - cv2.GaussianBlur(picture, (0, 0), 3)
        grain = np.roll(grain, -62, axis=0)  # the veneer's own speckle, from above the switches
        filled = np.clip(filled + grain, 0, 255).astype(np.uint8)
        out = paste(out, filled, cv2.GaussianBlur(hole, (0, 0), 1) / 255)
        plate = np.zeros(out.shape[:2], np.uint8)
        radius = (y1 - y0) // 2
        cv2.line(plate, (x0 + radius, y0 + radius), (x1 - radius, y0 + radius), 255, 2 * radius)
        out = paste(out, shifted(picture, 0, -PLATE_DROP), shifted(cv2.GaussianBlur(plate, (0, 0), 0.8), 0, -PLATE_DROP) / 255)
    return out


def matrix(source: np.ndarray, where: np.ndarray, picture: np.ndarray) -> np.ndarray:
    """The move and scale that lays `source`'s dial (inside `where`) onto the same dial in `picture`."""
    sift = cv2.SIFT_create()
    (a, da), (b, db) = (sift.detectAndCompute(cv2.cvtColor(i, cv2.COLOR_RGB2GRAY), m)
                        for i, m in ((source, where), (picture, None)))
    good = [m for m, n in cv2.BFMatcher().knnMatch(da, db, k=2) if m.distance < 0.75 * n.distance]
    found, inliers = cv2.estimateAffinePartial2D(np.float32([a[m.queryIdx].pt for m in good]),
                                                 np.float32([b[m.trainIdx].pt for m in good]),
                                                 ransacReprojThreshold=2.0)
    if found is None or inliers.sum() < 20:
        raise SystemExit("a dial of the first picture was not found in the lower-row picture")
    return found


def compose(dials: np.ndarray, ovals: dict, picture: np.ndarray):
    """(RGBA base, {dial: matrix}). `ovals` are the dials' 0-to-1 ellipses over `dials`."""
    base = clean(picture)
    moves = {}
    for name, shape in ovals.items():
        move = matrix(dials, (shape > 0.5).astype(np.uint8) * 255, picture)
        moves[name] = move
        face = cv2.warpAffine(dials, move, SIZE, flags=cv2.INTER_LANCZOS4)
        base = paste(base, face, cv2.warpAffine(shape, move, SIZE))
    # The black around the leather is see-through: whatever dark area reaches the border.
    dark = (picture.max(2) < 30).astype(np.uint8)
    ring = cv2.copyMakeBorder(dark, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=1)
    cv2.floodFill(ring, None, (0, 0), 2)
    solid = (ring[1:-1, 1:-1] != 2).astype(np.uint8)
    solid = cv2.morphologyEx(solid, cv2.MORPH_OPEN,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31)))  # drops stray specks
    alpha = cv2.GaussianBlur(cv2.erode(solid, np.ones((3, 3), np.uint8)).astype(np.float32), (0, 0), 0.8)
    return np.dstack([base, np.round(alpha * 255).astype(np.uint8)]), moves


def load(path) -> np.ndarray:
    picture = np.asarray(Image.open(path).convert("RGB")).copy()
    if (picture.shape[1], picture.shape[0]) != SIZE:
        raise SystemExit(f"the lower-row picture must be {SIZE[0]}x{SIZE[1]}")
    return picture
