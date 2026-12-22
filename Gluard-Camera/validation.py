"""Deterministic skeleton stress tests. No footage or model required."""

import math
import random
from collections import Counter

from energy import MotionSession
from samples import sample


def inputs(t, kind):
    k = sample(t, {"side_step": "jack", "feet_lift": "squat", "veiled": "jack"}.get(kind, kind))[0][
        "keypoints"
    ]
    u = (1 - math.cos(2 * math.pi * t)) / 2
    if kind == "side_step":
        # Arms reach overhead, only one foot moves to the side.
        k[15]["pixel_x"] = 85
        k[16]["pixel_x"] = 115 + 80 * u
        k[14]["pixel_x"] = 115 + 40 * u
    if kind == "feet_lift":
        # Both ankles rise and knees flex while the hips stay in place.
        for i in (11, 12, 13, 14, 15, 16):
            k[i]["pixel_y"] -= 50 * u
    if kind == "veiled":
        k[9]["vis"] = 0.10
    if kind == "walk":
        for p in k:
            p["pixel_x"] += t * 40
        for i, sign in [(15, -1), (16, 1)]:
            k[i]["pixel_x"] += sign * 35 * math.sin(t * 2 * math.pi)
            k[i - 2]["pixel_x"] += sign * 15 * math.sin(t * 2 * math.pi)
            k[i - 6]["pixel_y"] += sign * 45 * math.sin(t * 2 * math.pi)
    return [{"keypoints": k}]


def trial(fps, seed, kind):
    rng = random.Random(seed)
    s = MotionSession(kg=65)
    n = 0
    scale = rng.uniform(0.65, 1.45)
    period = rng.uniform(1.55, 2.4) if kind in ("squat", "feet_lift") else rng.uniform(1.2, 1.8)
    t = rng.uniform(0, 1 / fps)
    while t < 2 + period * 4:
        rows = inputs(min(4, max(0, (t - 1) / period)), kind)
        for p in rows[0]["keypoints"]:
            for key in ("pixel_x", "pixel_y"):
                p[key] = scale * (p[key] + rng.gauss(0, 1.4))
        r = s.push(t, rows)
        n += 1
        t += rng.uniform(0.89, 1.11) / fps
    return (r["counts"]["squat"], r["counts"]["jumping_jack"])


def benchmark():
    for kind in ("squat", "jack", "side_step", "feet_lift", "walk", "veiled", "rest"):
        target = {"squat": (4, 0), "jack": (0, 4)}.get(kind, (0, 0))
        for fps in (4, 15):
            out = Counter(trial(fps, seed, kind) for seed in range(20))
            print(kind, fps, "exact", out[target], "/20", sorted(out.items()))


if __name__ == "__main__":
    benchmark()
