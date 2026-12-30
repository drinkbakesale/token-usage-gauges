"""The dashboard picture -> the same picture with no needles, lamp jewels, scene.json and React bundle.

    python3 -m scripts.gauge_cluster.build <target.png> <lower-row.png> <out dir>
    python3 -m scripts.gauge_cluster.build --rebundle <existing export dir> <out dir>

The picture is the artwork: nothing is generated. Only the needles, counters and lamps are drawn
live. Geometry below was read off ~/Downloads/gauge-dashboard-v3-target.png (pixels). The second
form rebuilds the app around an earlier export's scene and pictures.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import lower

HERE = Path(__file__).parent
RUNTIME = HERE.parents[1]
SIZE = (2043, 770)
QUALITY = 90
TOP = 110  # nothing above this line (the chrome rail) is repainted
# Each drawn bezel (centre x, y, radius x, y) and how far down it moves so the row follows the leather's arc.
BEZELS = {"session": (281.5, 318, 162, 171), "weekly": (612, 315.5, 160, 172), "tokens": (1012.5, 302, 230, 235),
          "controller": (1414.5, 317, 162, 174), "agents": (1751, 318, 165, 174)}
DROP = {"session": -20, "weekly": 50, "tokens": 90, "controller": 50, "agents": -20}
# Stretches of bare veneer in the picture, to repaint what the dials leave behind (x0, y0, x1, y1).
VENEER = [(480, 556, 1560, 624), (130, 62, 780, 138), (1250, 62, 1900, 138)]
HUES = {"green": 58, "amber": 17, "red": 2}  # OpenCV hue (0-179)

def on_arc(pivot, radius, reach, values) -> list:
    """(value, x, y) for values placed by their share of a sweep of ``reach`` degrees each side."""
    return [(value, pivot[0] + radius * math.sin(math.radians(reach * (2 * share - 1))),
             pivot[1] - radius * math.cos(math.radians(reach * (2 * share - 1))))
            for value, share in values.items()]


# ticks: (value, x, y) where the printed tick meets the arc. tip: the drawn needle's point.
# counter: the odometer window (x0, y0, x1, y1). lamp: (x, y, radius).
# donor: how to repaint the scale under the drawn needle: "mirror", or degrees to turn a clean
# stretch of the same colour onto it.
GAUGES = [
    {"id": "session", "label": "Today left", "max": 100, "rest": 74, "pivot": (286.7, 328.0), "hub": 17,
     "tip": (352.7, 222.0), "lamp": (285.7, 439.3, 18), "counter": (253, 393, 322, 412), "donor": "mirror",
     "ticks": [(0, 185.7, 294), (25, 241.3, 232.7), (50, 288.3, 224), (75, 337.3, 233.3), (100, 393.3, 296.7)]},
    {"id": "weekly", "label": "Weekly left", "max": 100, "rest": 26, "pivot": (616.3, 327.7), "hub": 17,
     "tip": (572.3, 225.0), "lamp": (613.7, 439.7, 18), "counter": (573, 393, 659, 412), "donor": "mirror",
     "ticks": [(0, 514.7, 294), (25, 571, 228.7), (50, 617.7, 222.3), (75, 667.3, 229), (100, 719, 296.7)]},
    {"id": "tokens", "label": "Burn rate", "max": 2, "rest": 1.0, "pivot": (1019.7, 315.7), "hub": 21,
     "tip": (979.3, 126.7), "lamp": (1019.3, 461.7, 21), "counter": (975, 401, 1058, 424), "donor": -10.5,
     "ticks": on_arc((1019.7, 315.7), 163, 90, {0: 0, 0.5: 0.25, 1.0: 0.5, 1.5: 0.75, 2.0: 1})},
    {"id": "controller", "label": "Builder / Session", "max": 1.5, "rest": 1.0, "pivot": (1415.0, 328.7), "hub": 17,
     "tip": (1462.3, 215.0), "lamp": (1415, 441, 18), "counter": (1390, 397, 1440, 417), "donor": "mirror",
     "ticks": [(0, 1303.3, 297.3), (0.5, 1366, 225), (0.75, 1414.3, 219), (1.0, 1463.3, 222.3), (1.5, 1521.7, 296.7)]},
    {"id": "agents", "label": "Brainpower", "max": 100, "rest": 50, "pivot": (1754.0, 328.3), "hub": 17,
     "tip": (1802.3, 214.0), "lamp": (1754, 441.7, 18), "counter": (1729, 398, 1781, 418), "donor": "mirror",
     "ticks": on_arc((1754.0, 328.3), 112, 74, {0: 0, 100 / 3: 1 / 3, 200 / 3: 2 / 3, 100: 1})},
]


def bearing(pivot, point) -> float:
    """Degrees clockwise from straight up."""
    return math.degrees(math.atan2(point[0] - pivot[0], pivot[1] - point[1]))


def anchors(gauge: dict) -> list[tuple[float, float]]:
    """(value, angle) pairs a needle is interpolated between."""
    return [(v, round(bearing(gauge["pivot"], (x, y)), 1)) for v, x, y in gauge["ticks"]]


def length(gauge: dict) -> float:
    return round(math.dist(gauge["pivot"], gauge["tip"]), 1)


def disc(shape, centre, radius) -> np.ndarray:
    mask = np.zeros(shape, np.uint8)
    cv2.circle(mask, (round(centre[0]), round(centre[1])), round(radius), 255, -1)
    return mask


def needle_mask(rgb: np.ndarray, gauge: dict) -> np.ndarray:
    """The drawn needle, its highlight and shadow: a wedge along pivot to tip, hub excluded."""
    (px, py), (tx, ty) = gauge["pivot"], gauge["tip"]
    ux, uy = (tx - px) / length(gauge), (ty - py) / length(gauge)
    end = (tx + 3 * ux, ty + 3 * uy)
    wide, narrow = 10, 5  # half widths
    corners = [(px - uy * wide, py + ux * wide), (end[0] - uy * narrow, end[1] + ux * narrow),
               (end[0] + uy * narrow, end[1] - ux * narrow), (px + uy * wide, py - ux * wide)]
    mask = np.zeros(rgb.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, np.int32(np.round(corners)), 255)
    mask[disc(mask.shape, gauge["pivot"], gauge["hub"]) > 0] = 0
    return mask


def clean_face(rgb: np.ndarray) -> np.ndarray:
    """Remove the five drawn needles: inpaint the dial, then lay clean scale back over the band."""
    masks = [needle_mask(rgb, g) for g in GAUGES]
    hubs = [disc(rgb.shape[:2], g["pivot"], g["hub"]) for g in GAUGES]
    face = cv2.inpaint(rgb, np.maximum.reduce(masks + hubs), 5, cv2.INPAINT_TELEA).astype(np.float32)
    yy, xx = np.mgrid[: rgb.shape[0], : rgb.shape[1]].astype(np.float32)
    for gauge, mask in zip(GAUGES, masks):
        px, py = gauge["pivot"]
        top = gauge["ticks"][len(gauge["ticks"]) // 2]
        radius = math.dist((px, py), top[1:])
        away = np.hypot(xx - px, yy - py)
        band = (mask > 0) & (away > radius - 8) & (away < radius + 17)
        if gauge["donor"] == "mirror":
            donor = cv2.remap(rgb, 2 * px - xx, yy, cv2.INTER_LINEAR)
        else:
            turn = cv2.getRotationMatrix2D((px, py), -gauge["donor"], 1.0)  # OpenCV turns anticlockwise
            donor = cv2.warpAffine(rgb, turn, (rgb.shape[1], rgb.shape[0]),
                                   flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        weight = cv2.GaussianBlur(band.astype(np.float32), (0, 0), 0.8)[..., None]
        face = donor.astype(np.float32) * weight + face * (1 - weight)
    out = np.clip(face, 0, 255).astype(np.uint8)
    for gauge, hub in zip(GAUGES, hubs):  # the drawn hubs stay, to sit over the live needles
        out[hub > 0] = rgb[hub > 0]
    return out


def oval(centre, radii, grow: float = 0.0, soft: float = 0.8) -> np.ndarray:
    """A feathered ellipse, 0 to 1, over the whole picture."""
    yy, xx = np.mgrid[: SIZE[1], : SIZE[0]].astype(np.float32)
    far = np.hypot((xx - centre[0]) / (radii[0] + grow), (yy - centre[1]) / (radii[1] + grow))
    return np.clip((1 - far) * min(radii) / soft + 0.5, 0, 1).astype(np.float32)


def veneer(picture: np.ndarray, hole: np.ndarray, patch: int = 56, lap: int = 20) -> np.ndarray:
    """Fill `hole` with patches of the picture's own veneer, each chosen to continue what is beside it."""
    rng = np.random.default_rng(7)  # the same picture every build
    out, known = picture.astype(np.float32), ~hole
    stock = [picture[y:y + patch, x:x + patch].astype(np.float32)
             for x0, y0, x1, y1 in VENEER for y in range(y0, y1 - patch + 1, 4) for x in range(x0, x1 - patch + 1, 9)]
    stock = np.stack(stock)
    ramp = np.minimum(1, (np.arange(patch) + 1) / lap)
    feather = np.outer(np.minimum(ramp, ramp[::-1]), np.minimum(ramp, ramp[::-1])).astype(np.float32)[..., None]
    weight = known.astype(np.float32)[..., None]
    for top in range(0, SIZE[1] - patch + 1, patch - lap):
        for left in [*range(0, SIZE[0] - patch, patch - lap), SIZE[0] - patch]:
            box = np.s_[top:top + patch, left:left + patch]
            if not (hole[box] & ~known[box]).any():
                continue
            picks = stock[rng.choice(len(stock), min(600, len(stock)), replace=False)]
            beside = known[box]
            best = picks[np.argmin(((picks - out[box]) ** 2 * beside[..., None]).sum((1, 2, 3)))] if beside.any() else picks[0]
            mine = np.where(hole[box][..., None], feather, 0)
            total = weight[box] * hole[box][..., None] + mine
            mixed = (out[box] * weight[box] * hole[box][..., None] + best * mine) / np.maximum(total, 1e-6)
            out[box] = np.where(hole[box][..., None], mixed, out[box])
            weight[box] = np.maximum(weight[box], mine)
            known[box] |= hole[box]
    return np.round(out).astype(np.uint8)


FONT = "/System/Library/Fonts/Supplemental/DIN Condensed Bold.ttf"
INK, RED = (224, 210, 184), (196, 38, 30)
# Every label is re-set in one face. (text, centre x, centre y, cap height); the drawn one is lifted first.
TITLE, SUB, FIGURE = 14, 11, 18
WORDS = [("TODAY", 287, 363, TITLE), ("RESET IN", 287, 383, SUB), ("WEEKLY", 616, 363, TITLE),
         ("RESET IN", 616, 383, SUB), ("BURN RATE", 1015, 358, TITLE + 2), ("LIMIT IN", 1018, 388, SUB + 1),
         ("BUILDER / SESSION", 1417, 365, TITLE), ("ACTIVE BUILDS", 1418, 386, SUB),
         ("BRAINPOWER", 1754, 365, TITLE), ("ACTIVE AGENTS", 1754, 386, SUB),
         *[(t, x, y, FIGURE) for t, x, y in (("E", 176, 265), ("\u00bc", 233, 212), ("\u00bd", 289, 202),
           ("\u00be", 344, 212), ("F", 393, 265), ("E", 505, 265), ("\u00bc", 563, 212), ("\u00bd", 618, 202),
           ("\u00be", 674, 212), ("F", 725, 265), ("0", 1295, 271), ("0.5", 1361, 207), ("1.0", 1471, 204),
           ("1.5", 1528, 267), ("\u00d7", 1412, 266))]]
# Drawn lettering to lift (x0, y0, x1, y1): titles with their second lines, then the figures of the small dials.
BOXES = [(240, 353, 334, 392), (570, 353, 662, 392), (945, 346, 1090, 398), (1335, 353, 1505, 395),
         (1690, 353, 1820, 395), (1283, 259, 1308, 283), (1345, 194, 1378, 219), (1450, 190, 1492, 217),
         (1508, 254, 1550, 280), (1398, 254, 1426, 279), (1738, 254, 1766, 279),
         *[(x - 19, y - 15, x + 19, y + 15) for x, y in ((176, 265), (233, 212), (289, 202), (344, 212), (393, 265),
                                                         (505, 265), (563, 212), (618, 202), (674, 212), (725, 265))]]
RINGS = [((1019.7, 315.7), 142, 203), ((1754.0, 328.3), 90, 150)]  # scales redrawn whole: pivot, radii


def relabel(face: np.ndarray) -> np.ndarray:
    """Print what the dials now measure: new titles, and new scales for burn rate and brainpower."""
    yy, xx = np.mgrid[: SIZE[1], : SIZE[0]]
    hsv = cv2.cvtColor(face, cv2.COLOR_RGB2HSV)
    pale = cv2.cvtColor(face, cv2.COLOR_RGB2GRAY) > 62
    red = ((hsv[..., 0] < 9) | (hsv[..., 0] > 170)) & (hsv[..., 1] > 130) & (hsv[..., 2] > 70)
    where = np.zeros(pale.shape, bool)
    for x0, y0, x1, y1 in BOXES:
        where[y0:y1, x0:x1] = True
    for (px, py), inner, outer in RINGS:
        far = np.hypot(xx - px, yy - py)
        where |= (far >= inner) & (far <= outer) & (yy <= py + 14)
    ink = cv2.dilate(((pale | red) & where).astype(np.uint8) * 255, np.ones((5, 5), np.uint8))
    clean = cv2.inpaint(face, ink, 4, cv2.INPAINT_TELEA)

    big = 4
    layer = Image.new("RGBA", (SIZE[0] * big, SIZE[1] * big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    def write(text, x, y, cap):
        top, bottom = ImageFont.truetype(FONT, 100).getbbox("H")[1::2]
        font = ImageFont.truetype(FONT, round(100 * cap * big / (bottom - top)))
        spacing = 0.08 * cap * big
        widths = [font.getlength(letter) for letter in text]
        left = x * big - (sum(widths) + spacing * (len(text) - 1)) / 2
        for letter, width in zip(text, widths):
            draw.text((left, y * big), letter, font=font, fill=INK, anchor="lm")
            left += width + spacing

    def scale(pivot, radius, reach, ticks, red_from, words):
        def at(share, r):
            turn = math.radians(reach * (2 * share - 1))
            return ((pivot[0] + r * math.sin(turn)) * big, (pivot[1] - r * math.cos(turn)) * big)

        def arc(r, start, colour, width):
            draw.line([at(start + (1 - start) * i / 90, r) for i in range(91)], fill=colour, width=width * big, joint="curve")

        arc(radius + 4, red_from, RED, 9)
        arc(radius, 0, INK, 2)
        for i in range(ticks + 1):
            long = i % 5 == 0
            draw.line([at(i / ticks, radius), at(i / ticks, radius + (14 if long else 9))], fill=INK,
                      width=(3 if long else 2) * big)
        for text, share, out, cap in words:
            x, y = at(share, radius + out)
            write(text, x / big, y / big, cap)

    scale((1019.7, 315.7), 154, 90, 40, 1.25 / 2,
          [(text, i / 4, 30, FIGURE + 2) for i, text in enumerate(("0", "0.5", "1.0", "1.5", "2.0"))])
    scale((1754.0, 328.3), 105, 74, 30, 0.8,
          [(text, i / 3, 28, FIGURE - 4) for i, text in enumerate(("LOW", "MID", "HIGH", "MAX"))])
    for word in WORDS:
        write(*word)
    layer = np.asarray(layer.resize(SIZE, Image.LANCZOS), np.float32)
    alpha = layer[..., 3:] / 255
    return np.round(layer[..., :3] * alpha + clean * (1 - alpha)).astype(np.uint8)


def arrange(face: np.ndarray) -> np.ndarray:
    """The dials moved by DROP, each with its shadow, over veneer repainted where they were."""
    hole = np.zeros(face.shape[:2], bool)
    for x, y, rx, ry in BEZELS.values():
        hole |= oval((x, y + 6), (rx, ry), grow=14) > 0.5
    hole[:TOP] = False
    plate = veneer(face, hole).astype(np.float32)
    for name, (x, y, rx, ry) in BEZELS.items():
        down = DROP[name]
        shadow = cv2.GaussianBlur(oval((x + 3, y + down + 9), (rx, ry), grow=3), (0, 0), 7)
        plate *= 1 - 0.6 * shadow[..., None]
        alpha = oval((x, y + down), (rx, ry), grow=1)[..., None]
        moved = np.roll(face, down, axis=0)
        plate = moved * alpha + plate * (1 - alpha)
    return np.round(plate).astype(np.uint8)


def recolour(crop: np.ndarray, centre, radius: float, hue: int) -> np.ndarray:
    """Turn a lit jewel to `hue`, keeping its own brightness and facets."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV).astype(np.float32)
    yy, xx = np.mgrid[: crop.shape[0], : crop.shape[1]]
    far = np.hypot(xx - centre[0], yy - centre[1])
    weight = np.clip((radius - far) / 3, 0, 1) * np.clip((hsv[..., 1] - 60) / 60, 0, 1)
    turned = hsv.copy()
    turned[..., 0] = hue
    out = cv2.cvtColor(turned.astype(np.uint8), cv2.COLOR_HSV2RGB).astype(np.float32)
    return np.round(out * weight[..., None] + crop * (1 - weight[..., None])).astype(np.uint8)


def jewel(rgb: np.ndarray, gauge: dict, hue: int) -> tuple[np.ndarray, list[int]]:
    """This gauge's drawn lamp, bezel and all, in `hue`, and the box it goes in."""
    x, y, radius = gauge["lamp"]
    reach = radius + 3
    left, top = round(x) - reach, round(y) - reach
    crop = rgb[top:top + 2 * reach, left:left + 2 * reach]
    centre = (x - left, y - top)
    alpha = cv2.GaussianBlur(disc(crop.shape[:2], centre, radius + 1), (0, 0), 0.8)
    return np.dstack([recolour(crop, centre, radius, hue), alpha]), [left, top, 2 * reach, 2 * reach]


def pivot_cap(rgb: np.ndarray, gauge: dict) -> tuple[np.ndarray, list[int]]:
    """The drawn centre cap, cut out so it can sit on top of the live needle."""
    (x, y), radius = gauge["pivot"], gauge["hub"]
    reach = radius + 2
    left, top = round(x) - reach, round(y) - reach
    crop = rgb[top:top + 2 * reach, left:left + 2 * reach]
    alpha = cv2.GaussianBlur(disc(crop.shape[:2], (x - left, y - top), radius - 1), (0, 0), 0.6)
    return np.dstack([crop, alpha]), [left, top, 2 * reach, 2 * reach]


def build(target: Path, lower_target: Path, out: Path) -> dict:
    rgb = np.asarray(Image.open(target).convert("RGB")).copy()
    if (rgb.shape[1], rgb.shape[0]) != SIZE:
        raise SystemExit(f"geometry is for a {SIZE[0]}x{SIZE[1]} picture, got {rgb.shape[1]}x{rgb.shape[0]}")
    picture = lower.load(lower_target)
    node_modules()  # fail before anything is written
    assets = out / "assets"
    shutil.rmtree(assets, ignore_errors=True)  # no file from an earlier build may ship
    assets.mkdir(parents=True)

    def save(pixels: np.ndarray, name: str) -> str:
        path = assets / f"{name}.webp"
        Image.fromarray(pixels).save(path, quality=QUALITY, method=6)
        return path.rename(assets / f"{name}-{digest(path)}.webp").name

    ovals = {name: oval((x, y + DROP[name]), (rx, ry), grow=1) for name, (x, y, rx, ry) in BEZELS.items()}
    base, moves = lower.compose(arrange(relabel(clean_face(rgb))), ovals, picture)
    seen = np.argwhere(base[..., 3] > 0)
    (top, left), (bottom, right) = seen.min(0), seen.max(0) + 1
    # The top edge's faint anti-aliased rows would show as a gap under the screen's top: start at solid leather.
    top = int(next(y for y in range(top, bottom) if (base[y, :, 3] > 200).sum() > 0.3 * (right - left)))
    scene = {"face": save(base[top:bottom, left:right], "face"),
             "box": [int(left), int(top), int(right - left), int(bottom - top)], "gauges": []}
    for gauge in GAUGES:
        name = gauge["id"]
        down, move = DROP[name], moves[name]
        scale = math.hypot(move[0, 0], move[0, 1])

        def at(x, y):
            return [round(float(v), 1) for v in move @ (x, y + down, 1)]

        def placed(box):
            x, y, w, h = box
            return [*at(x, y), round(w * scale, 1), round(h * scale, 1)]

        hub, hub_box = pivot_cap(rgb, gauge)
        lamps, lamp_box = {}, None
        for colour, hue in HUES.items():
            pixels, lamp_box = jewel(rgb, gauge, hue)
            lamps[colour] = save(pixels, f"lamp_{name}_{colour}")
        x0, y0, x1, y1 = gauge["counter"]
        scene["gauges"].append({
            "id": name, "label": gauge["label"], "max": gauge["max"], "rest": gauge["rest"],
            "pivot": at(*gauge["pivot"]), "length": round(length(gauge) * scale, 1), "anchors": anchors(gauge),
            "counter": [*at(x0, y0), *at(x1, y1)],
            "hub": {"art": save(hub, f"hub_{name}"), "box": placed(hub_box)},
            "lamp": {"art": lamps, "box": placed(lamp_box)}})
    scene["bars"] = [{key: bar[key] for key in ("id", "label", "anchors", "span", "counter")} for bar in lower.BARS]
    cut = lower.sprites(picture)
    scene["toggles"] = []
    for name in lower.SWITCHES:
        art = {position: save(cut[name, position][0], f"toggle_{name}_{position}") for position in lower.DRAWN}
        scene["toggles"].append({"id": name, "box": cut[name, "up"][1], "art": art})
    bundle(scene, out)
    return scene


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def stamp(out: Path) -> None:
    """Name the script by its content in the page, so a browser never runs a cached older build."""
    page = out / "index.html"
    page.write_text(page.read_text().replace('src="app.js"', f'src="app.js?h={digest(out / "app.js")}"'))


def node_modules() -> Path:
    """react and esbuild: GAUGE_NODE_MODULES, this checkout, or the main checkout it was made from."""
    wanted = os.environ.get("GAUGE_NODE_MODULES")
    if wanted:
        places = [Path(wanted)]
    else:
        places = [RUNTIME / "node_modules"]
        places += [main / "node_modules"
                   for main in main_checkouts(HERE.parents[1] / ".git")]
    for place in places:
        if (place / ".bin" / "esbuild").exists():
            return place.resolve()
    raise SystemExit(f"esbuild not found in {', '.join(map(str, places))}; set GAUGE_NODE_MODULES")


def main_checkouts(link: Path) -> list[Path]:
    """In a worktree .git is a file naming <main>/.git/worktrees/<name>; a clone that borrows its
    objects lists <main>/.git/objects in .git/objects/info/alternates."""
    if link.is_file():
        return [Path(link.read_text().split(":", 1)[1].strip()).parents[2]]
    alternates = link / "objects" / "info" / "alternates"
    if not alternates.is_file():
        return []
    return [Path(line).parents[1] for line in alternates.read_text().splitlines() if line.startswith("/")]


def bundle(scene: dict, out: Path) -> None:
    modules = node_modules()
    source = out / "src"
    source.mkdir(exist_ok=True)
    for path in sorted((HERE / "react").iterdir()):
        if path.suffix in (".ts", ".tsx"):
            shutil.copy(path, source / path.name)
    (source / "scene.json").write_text(json.dumps(scene, indent=1))
    shutil.copy(HERE / "react" / "index.html", out / "index.html")
    subprocess.run([str(modules / ".bin/esbuild"), str(source / "main.tsx"), "--bundle", "--minify",
                    "--jsx=automatic", f"--outfile={out / 'app.js'}"],
                   check=True, env={"NODE_PATH": str(modules), "PATH": "/usr/bin:/bin:/opt/homebrew/bin"})
    stamp(out)


def pictures(scene: dict) -> list[str]:
    """Every file under assets/ the app can ask for."""
    names = [scene["face"]]
    for gauge in scene["gauges"]:
        names += [gauge["hub"]["art"], *gauge["lamp"]["art"].values()]
    for toggle in scene["toggles"]:
        names += toggle["art"].values()
    return names


def rebundle(existing: Path, out: Path) -> dict:
    """A complete export in `out` from `existing`'s scene and pictures; `existing` is only read."""
    existing, out = existing.resolve(), out.resolve()
    if out == existing or existing in out.parents or out in existing.parents:
        raise SystemExit(f"output {out} must be separate from the existing export {existing}")
    try:
        scene = json.loads((existing / "src" / "scene.json").read_text())
        names = pictures(scene)
    except OSError as error:
        raise SystemExit(f"offline rebundle: cannot read {existing / 'src' / 'scene.json'}: {error.strerror}")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise SystemExit(f"offline rebundle: invalid scene.json: {error!r}")
    bad = [n for n in names if not isinstance(n, str) or Path(n).name != n]
    if bad:
        raise SystemExit(f"offline rebundle: scene.json names files outside assets/: {bad}")
    missing = [n for n in names if not (existing / "assets" / n).is_file()]
    if missing:
        raise SystemExit(f"offline rebundle: missing assets, nothing was generated: {', '.join(missing)}")
    node_modules()  # fail before anything is written
    assets = out / "assets"
    shutil.rmtree(assets, ignore_errors=True)
    shutil.rmtree(out / "src", ignore_errors=True)
    assets.mkdir(parents=True)
    for name in names:
        shutil.copyfile(existing / "assets" / name, assets / name)
    bundle(scene, out)
    return scene


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 3 and args[0] == "--rebundle":
        rebundle(Path(args[1]), Path(args[2]))
    elif len(args) == 3 and not args[0].startswith("-"):
        build(Path(args[0]), Path(args[1]), Path(args[2]))
    else:
        raise SystemExit("usage: build (<target.png> <lower-row target.png> <out dir> | --rebundle <existing export dir> <out dir>)")
