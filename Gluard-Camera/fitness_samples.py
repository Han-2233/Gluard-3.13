"""Parametric exercise illustrations; recognition receives only coordinates."""

from math import cos, sin, pi
from samples import scene
from fitness import EXTRA


def pose_at(t, key, side=0):
    u = (1 - cos(2 * pi * t)) / 2
    rows = scene(0)
    p = rows[0]["keypoints"]

    def xy(j, x, y):
        p[j].update(pixel_x=x, pixel_y=y)

    for i, d in enumerate((-1, 1)):
        if key == "single_side" and side == i or key == "step_jack":
            a = 0.11 + u * (1.46 if key == "single_side" else 2.63)
            for j, h in [(7, 54), (9, 109)]:
                xy(j + i, 320 + d * (35 + h * sin(a)), 162 + h * cos(a))
            if key == "step_jack" and i == side:
                for j, h in [(13, 36), (15, 72)]:
                    xy(j + i, 320 + d * (19 + h * u), 332 if j == 13 else 405)
        if key == "free_curl":
            xy(7 + i, 320 + d * 40, 212)
            xy(9 + i, 320 + d * (42 - 12 * u), 212 + 55 * cos(2.89 * u))
        if key == "high_pull":
            xy(7 + i, 320 + d * (40 + 45 * u), 214 - 60 * u)
            xy(9 + i, 320 + d * (32 - 16 * u), 263 - 78 * u)
        if key == "rotate":
            for j, h in [(5, 35), (7, 90), (9, 145)]:
                xy(
                    j + i,
                    320 + d * h * cos(1.24 * u) + (-1 if side == 0 else 1) * u * (j - 5) * 9,
                    162,
                )
        if key == "rotator":
            xy(7 + i, 320 + d * 89, 162)
            xy(9 + i, 320 + d * 87, 162 + 52 * cos(pi * u))
        if key == "sumo":
            xy(13 + i, 320 + d * (43 + 31 * u), 332 + 16 * u)
            xy(15 + i, 320 + d * 65, 405)
        if key == "side_knee":
            v = u if side == i else 0
            xy(7 + i, 320 + d * (68 - 17 * v), 191 + 46 * v)
            xy(9 + i, 320 + d * (44 + 9 * v), 142 + 52 * v)
            xy(13 + i, 320 + d * (19 + 29 * v), 332 - 72 * v)
            xy(15 + i, 320 + d * (19 + 7 * v), 405 - 78 * v)
    if key == "sumo":
        for j in range(13):
            p[j]["pixel_y"] += 53 * u
    return rows


def replay(t):
    k = list(EXTRA)[int(t // 3) % len(EXTRA)]
    return pose_at(min(1, max(0, (t % 3 - 0.36) / 2.28)), k)
