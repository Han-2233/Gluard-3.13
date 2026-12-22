"""Parametric skeletons for deterministic replay, no motion labels to Workout."""

from math import cos, pi, sin
from samples import scene
from daily import EXERCISES


def example(t, key, side=0):
    pts = scene(0)[0]["keypoints"]
    u = (1 - cos(2 * pi * t)) / 2

    def xy(i, x, y):
        pts[i].update(pixel_x=x, pixel_y=y)

    def pos(i):
        return pts[i]["pixel_x"], pts[i]["pixel_y"]

    def add(i, x, y):
        x0, y0 = pos(i)
        xy(i, x0 + x, y0 + y)

    d = -1 if side == 0 else 1
    for i, h in enumerate((-1, 1)):
        if key == "overhead" or key == "reach" and i == side or key == "lateral":
            theta = 0.10 + u * (1.46 if key == "lateral" else 2.68)
            for j, length in [(7, 55), (9, 110)]:
                xy(j + i, 320 + h * (35 + length * sin(theta)), 162 + length * cos(theta))
        if key == "chest":
            xy(7 + i, 320 + h * (45 + 45 * u), 162 + 32 * (1 - u))
            xy(9 + i, 320 + h * (10 + 135 * u), 162 + 16 * (1 - u))
        if key == "press":
            xy(7 + i, 320 + h * (78 - 33 * u), 162 + 23 - 78 * u)
            xy(9 + i, 320 + h * (72 - 30 * u), 162 - 26 - 84 * u)
    if key == "bend":
        for i in range(11):
            x, y = pos(i)
            angle = d * 0.45 * u
            xy(
                i,
                320 + (x - 320) * cos(angle) - (y - 262) * sin(angle),
                262 + (x - 320) * sin(angle) + (y - 262) * cos(angle),
            )
    if key in ("knee", "march"):
        y = u * (71 if key == "knee" else 35)
        add(13 + side, d * 15 * u, -y)
        add(15 + side, -d * 11 * u, -y * 0.92)
    if key == "heel":
        add(15 + side, d * 67 * u, -69 * u)
    if key == "leg_side":
        for j, length in [(13, 70), (15, 143)]:
            xy(j + side, 320 + d * (19 + sin(u * 0.84) * length), 262 + cos(u * 0.84) * length)
    if key == "lunge":
        for j in range(13):
            add(j, -26 * u, 46 * u)
        xy(15, 245, 405)
        xy(16, 395, 405)
        xy(13, 273 - 45 * u, 332 + 19 * u)
        xy(14, 367 - 34 * u, 332 + 28 * u)
    return [dict(keypoints=pts)]


def daily_scene(t):
    n = int(t // 3)
    key = list(EXERCISES)[n % len(EXERCISES)]
    return example(min(1, max(0, (t % 3 - 0.38) / 2.24)), key)
