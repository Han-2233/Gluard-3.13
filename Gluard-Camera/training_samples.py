"""Repeatable full cycles. Used for demonstrations and regression checks only."""

from math import sin, cos, pi
from daily_samples import example
from samples import scene, arm_example

ORDER = (
    "burpee",
    "pushup",
    "knee_push",
    "situp",
    "crunch",
    "bridge",
    "leg_raise",
    "climber",
    "tap",
    "plank_jack",
    "hinge",
    "side_lunge",
    "cross",
    "punch",
)


def row(xy):
    return [dict(keypoints=[dict(pixel_x=x, pixel_y=y, vis=1.0) for x, y in xy])]


def legs_and_arms(mid, spread=6):
    xy = [(mid[0][0] - 32, mid[0][1] - 12)] * 5
    for x, y in mid:
        xy.extend([(x - spread, y - 2), (x + spread, y + 2)])
    return xy


def base_xy(r):
    return [(v["pixel_x"], v["pixel_y"]) for v in r[0]["keypoints"]]


def burpee(u):
    stand = base_xy(scene(0))
    tuck = legs_and_arms(
        [(263, 303), (253, 357), (268, 420), (340, 333), (301, 356), (340, 418)], 12
    )
    floor = base_xy(arm_example(0, "pushup"))
    air = [(x, y - 35) for x, y in base_xy(example(0.5, "overhead"))]
    poses = [stand, tuck, floor, floor, tuck, air, stand]
    phase = min(5, int(u * 6))
    # Hold poses across adjacent samples, interpolate only the transitions.
    z = min(1, max(0, (u * 6 - phase - 0.20) / 0.55))
    return row(
        [
            (x + z * (a - x), y + z * (b - y))
            for (x, y), (a, b) in zip(poses[phase], poses[phase + 1])
        ]
    )


def exercise(t, key, side=0):
    u = (1 - cos(2 * pi * t)) / 2
    if key == "burpee":
        return burpee(t % 1)
    if key in ("pushup", "knee_push"):
        xy = base_xy(arm_example(t, "pushup"))
        if key == "knee_push":
            xy[13:17] = [(409, 329), (421, 334), (468, 260), (478, 263)]
        return row(xy)
    if key in ("situp", "crunch", "leg_raise", "bridge"):
        a = u * {"situp": 1.18, "crunch": 0.42, "leg_raise": 0, "bridge": 0}[key]
        hy = 338 - (40 * u if key == "bridge" else 0)
        sx, sy = 300 - 112 * cos(a), 338 - 112 * sin(a)
        if key == "leg_raise":
            b = 1.26 * u
            k = (300 + 88 * cos(b), hy - 88 * sin(b))
            f = (300 + 176 * cos(b), hy - 176 * sin(b))
        else:
            k = (369, 278)
            f = (435, 338)
        xy = legs_and_arms([(sx, sy), (sx + 19, sy - 39), (sx - 29, sy - 17), (300, hy), k, f])
        if key in ("bridge", "leg_raise"):
            xy[7:11] = [(230, 334), (243, 339), (283, 338), (295, 341)]
        return row(xy)
    if key in ("tap", "climber", "plank_jack"):
        xy = legs_and_arms(
            [(182, 215), (187, 285), (193, 356), (308, 262), (393, 306), (480, 351)], 15
        )
        d = 1 if side == 0 else -1
        if key == "tap":
            xy[9 + side] = (193 + d * (27 * u - 15), 356 - 141 * u)
            xy[7 + side] = (187 + d * (6 * u - 15), 285 - 39 * u)
        if key == "climber":
            xy[13 + side] = (393 - d * 15 - 155 * u, 306 + 5 * u)
            xy[15 + side] = (480 - d * 15 - 133 * u, 351 - 23 * u)
        if key == "plank_jack":
            xy[15:17] = [(465 - 59 * u, 349 - 7 * u), (495 + 59 * u, 353 - 7 * u)]
            xy[13:15] = [(378 - 29 * u, 304), (408 + 29 * u, 308)]
        return row(xy)
    xy = base_xy(example(t, "knee" if key == "cross" else "none", side))
    d = -1 if side == 0 else 1
    if key == "hinge":
        a = 1.25 * u
        for j in range(11):
            x, y = xy[j]
            xy[j] = (
                320 + (x - 320) * cos(a) - (y - 262) * sin(a),
                262 + (x - 320) * sin(a) + (y - 262) * cos(a),
            )
    if key == "side_lunge":
        xy[15:17] = [(217, 405), (423, 405)]
        for j in range(13):
            x, y = xy[j]
            xy[j] = (x + d * u * 52, y + 52 * u)
        xy[13 + side] = (320 + d * (61 + 66 * u), 332 + 13 * u)
        xy[14 - side] = (320 - d * (61 - 26 * u), 332 + 26 * u)
    if key == "cross":
        xy[8 - side] = (320 - d * 45 + d * 69 * u, 178 + 72 * u)
        xy[10 - side] = (320 - d * 48 + d * 47 * u, 125 + 69 * u)
    if key == "punch":
        for i, h in enumerate((-1, 1)):
            v = u if i == side else 0
            xy[7 + i] = (320 + h * (51 + 42 * v), 208 - 46 * v)
            xy[9 + i] = (320 + h * (36 + 108 * v), 147 + 15 * v)
    return row(xy)


def training_scene(t):
    i = int(t // 4)
    if i >= len(ORDER) or t % 4 < 0.15:
        return []
    return exercise(min(1, max(0, (t % 4 - 0.50) / 3.1)), ORDER[i])
