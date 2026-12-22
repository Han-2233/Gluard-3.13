"""Analytical examples for the in-app exercise guide. No labels are passed to Workout."""

from math import cos, sin, tau, hypot, sqrt
from gym import PEDALS


def hinge(a, b, r, side):
    x, y = a
    dx, dy = b[0] - x, b[1] - y
    d = hypot(dx, dy)
    f = side * sqrt(max(0, r * r - d * d / 4)) / max(d, 1)
    return x + dx / 2 + dy * f, y + dy / 2 - dx * f


def gym_scene(kind, t):
    period = 1 if kind == "bike" else 1.5 if kind == "elliptical" else 2.5
    return motion(kind, max(0, t - 0.20) / period)


def motion(kind, cycles):
    phase = tau * cycles
    u = (1 - cos(phase)) / 2
    front = kind in ("pulldown", "pec")
    xy = [None] * 17
    for j, side in [(5, -1), (6, 1)]:
        x = 280 + side * (20 if front else 9)
        y = 245
        sx = x + side * 15 if front else x
        sy = y - 100
        k = (x + (side * 15 if front else 70), y + 9)
        a = (k[0], y + 85)
        if kind in PEDALS:
            y = 219
            if kind == "bike":
                sx, sy = x + 45, y - 89
                a = x + 26 + side * 27 * sin(phase), y + 101 + side * 29 * cos(phase)
                w = sx + 64, sy + 53
            else:
                sy = y - 100
                a = x + side * 31 * sin(phase), y + 133 + side * 15 * cos(phase)
                w = sx + 73 - side * 24 * sin(phase), sy + 8
            k = hinge((x, y), a, 77, 1)
            e = hinge((sx, sy), w, 54, -1)
        elif kind == "erg":
            x += 34 - 76 * u
            y = 281
            sx = x + 24 - 40 * u
            sy = y - 98
            a = 383 + side * 9, y + 46
            k = hinge((x, y), a, 77, 1)
            w = sx + 100 - 71 * u, sy + 27 + 14 * u
            e = hinge((sx, sy), w, 54, -1)
        elif kind == "leg_ext":
            a = k[0] + 74 * sin(u * 1.49), k[1] + 74 * cos(u * 1.49)
            e = x, sy + 49
            w = x + 43, sy + 80
        elif kind == "pec":
            e = sx + side * (51 - 44 * u), sy + 3
            w = sx + side * (91 - 113 * u), sy - 7
        elif kind == "pulldown":
            w = sx + side * 32, sy - 99 + 102 * u
            e = hinge((sx, sy), w, 54, -side)
        else:
            press = kind == "machine_press"
            q = u if press else 1 - u
            w = sx + 29 + 75 * q, sy + (9 if press else 47 - 13 * q)
            e = hinge((sx, sy), w, 55, -1)
        xy[j::2] = [(sx, sy), e, w, (x, y), k, a]
    xy[:5] = [(sum(xy[i][0] for i in (5, 6)) / 2, sy - 34)] * 5
    return [dict(keypoints=[dict(pixel_x=x, pixel_y=y, vis=1.0) for x, y in xy])]
