"""The dashboard cut from its picture: needle angles, needle removal, lamp colours."""

import numpy as np

from scripts.gauge_cluster import build, lower


def test_needle_angles_rise_with_value():
    for gauge in build.GAUGES:
        points = build.anchors(gauge)
        assert [v for v, _ in points] == sorted(v for v, _ in points)
        assert [a for _, a in points] == sorted(a for _, a in points), gauge["id"]
        assert points[-1][0] == gauge["max"]
        assert build.length(gauge) > gauge["hub"]


def test_needle_mask_covers_the_needle_and_spares_the_hub():
    picture = np.zeros((build.SIZE[1], build.SIZE[0], 3), np.uint8)
    for gauge in build.GAUGES:
        mask = build.needle_mask(picture, gauge)
        (px, py), (tx, ty) = gauge["pivot"], gauge["tip"]
        assert mask[round((py + ty) / 2), round((px + tx) / 2)]
        assert not mask[round(py), round(px)]


def test_cleaning_removes_a_drawn_needle():
    picture = np.full((build.SIZE[1], build.SIZE[0], 3), 30, np.uint8)
    for gauge in build.GAUGES:
        picture[build.needle_mask(picture, gauge) > 0] = (220, 30, 20)
    face = build.clean_face(picture)
    for gauge in build.GAUGES:
        (px, py), (tx, ty) = gauge["pivot"], gauge["tip"]
        assert face[round((py + ty) / 2), round((px + tx) / 2)][0] < 60, gauge["id"]


def test_lamps_are_recoloured_from_the_drawn_jewel():
    crop = np.zeros((41, 41, 3), np.uint8)
    crop[10:31, 10:31] = (20, 200, 30)
    red = build.recolour(crop, (20, 20), 12, build.HUES["red"])
    assert red[20, 20][0] > 150 and red[20, 20][1] < 60


def test_the_lower_row_is_cleaned_of_pointers_percentages_and_gpt():
    picture = np.full((lower.SIZE[1], lower.SIZE[0], 3), 30, np.uint8)
    for bar in lower.BARS:
        x = round(bar["drawn"])
        picture[540:566, x - 2:x + 3] = (220, 30, 20)  # the painted pointer
        x0, y0, x1, y1 = bar["left"]
        picture[y0 + 6:y1 - 6, x0 + 10:x1 - 10] = 220  # "% LEFT"
    picture[490:505, 1380:1410] = 220  # "GPT"
    cleaned = lower.clean(picture)
    for bar in lower.BARS:
        assert cleaned[552, round(bar["drawn"])][0] < 80
        x0, y0, x1, y1 = bar["left"]
        assert cleaned[(y0 + y1) // 2, (x0 + x1) // 2].max() < 80
    assert cleaned[497, 1390].max() < 80


def test_each_switch_position_is_cut_from_the_switch_drawn_that_way():
    picture = np.zeros((lower.SIZE[1], lower.SIZE[0], 3), np.uint8)
    cut = lower.sprites(picture)
    assert set(cut) == {(name, position) for name in ("eco", "boost") for position in ("up", "down")}
    assert np.array_equal(cut["eco", "up"][0], cut["boost", "up"][0])
    assert cut["eco", "up"][1][0] < cut["boost", "up"][1][0]  # placed at its own switch


def test_dials_move_down_into_the_arc():
    face = np.full((build.SIZE[1], build.SIZE[0], 3), 40, np.uint8)
    x, y = 1012, 302
    face[y - 3:y + 3, x - 3:x + 3] = 250  # a mark on the middle dial
    moved = build.arrange(face)
    assert moved[y + build.DROP["tokens"], x][0] > 240 and moved[y, x][0] < 80
    assert build.DROP["tokens"] > build.DROP["weekly"] > build.DROP["session"]


def test_each_build_loads_its_script_under_a_new_address(tmp_path):
    seen = []
    for script in ("one", "two"):
        (tmp_path / "index.html").write_text('<script src="app.js"></script>')
        (tmp_path / "app.js").write_text(script)
        build.stamp(tmp_path)
        seen.append((tmp_path / "index.html").read_text())
    assert seen[0] != seen[1] and all('src="app.js?h=' in page for page in seen)
