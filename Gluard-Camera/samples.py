"""Synthetic examples. No images or live inputs."""

import math


def sample(t, kind="rest", scale=1):
    z = (1 - math.cos(2 * math.pi * t)) / 2
    j = z if kind == "jack" else 0
    s = z if kind == "squat" else 0
    d = 20 * math.sin(4 * math.pi * t) if kind == "rope" else 0
    xy = [(100, 20)] * 5 + [
        (80, 80),
        (120, 80),
        (75, 120),
        (125, 120),
        (70, 170 - 160 * j),
        (130, 170 - 160 * j),
        (85, 180 + 50 * s),
        (115, 180 + 50 * s),
        (85 - 40 * s, 250),
        (115 + 40 * s, 250),
        (85 - 45 * j, 320),
        (115 + 45 * j, 320),
    ]
    return [
        dict(keypoints=[dict(pixel_x=x * scale, pixel_y=(y + d) * scale, vis=1) for x, y in xy])
    ]


def scene(t, mode="auto"):
    """One scripted loop with standing and floor work. No action label is passed to the engine."""
    t = t % 28
    if mode == "curl":
        return arm_example(t / 2, "curl")
    if mode == "auto" and t >= 21.2:
        return arm_example(max(0, min(2, (t - 21.5) / 3)), "pushup")
    x = 320
    j = s = raise_left = raise_right = step = jump = 0.0
    if mode == "rope":
        if t > 1:
            jump = 18 * (1 - math.cos(4 * math.pi * t)) / 2
    elif 1.5 <= t < 4.5:
        raise_left = max(0, min(1, (t - 1.5) * 2, (4.5 - t) * 2))
    elif 5.0 <= t < 9.0:
        s = (1 - math.cos(math.pi * (t - 5))) / 2
    elif 10 <= t < 14.5:
        j = (1 - math.cos(2 * math.pi * (t - 10) / 1.5)) / 2
        raise_left = raise_right = j
    elif 15 <= t < 20:
        u = t - 15
        x = 320 + 120 * math.sin(2 * math.pi * u / 5)
        step = math.sin(2 * math.pi * u)
    y = 162 + 51 * s - jump
    xy = [(x, y - 41)] * 5 + [(x - 35, y), (x + 35, y)]
    arms = []
    for sign, lift in [(-1, raise_left), (1, raise_right)]:
        a = 2.62 * lift + 0.12 + sign * step * 0.27
        arms.append(
            [
                (x + sign * (35 + length * math.sin(a)), y + length * math.cos(a))
                for length in (56, 110)
            ]
        )
    xy.extend([arms[0][0], arms[1][0], arms[0][1], arms[1][1]])
    xy.extend(
        [
            (x - 19, y + 100),
            (x + 19, y + 100),
            (x - 19 - 43 * s - 20 * j + 14 * step, 332 + 11 * s - jump),
            (x + 19 + 43 * s + 20 * j - 14 * step, 332 + 11 * s - jump),
            (x - 19 - 48 * j + 30 * step, 405 - 12 * j - jump),
            (x + 19 + 48 * j - 30 * step, 405 - 12 * j - jump),
        ]
    )
    return [dict(keypoints=[dict(pixel_x=u, pixel_y=v, vis=1.0) for u, v in xy])]


def arm_example(t, kind):
    """Analytical motion curves for demonstrating full cycles; no photos."""
    u = (1 - math.cos(2 * math.pi * t)) / 2
    if kind == "curl":
        rows = sample(0, scale=1.25)
        k = rows[0]["keypoints"]
        for z in k:
            z["pixel_x"] += 190
            z["pixel_y"] += 30
        for side, direction in ((0, -1), (1, 1)):
            shoulder = k[5 + side]
            x = shoulder["pixel_x"]
            y = shoulder["pixel_y"] + 66
            k[7 + side].update(pixel_x=x, pixel_y=y)
            k[9 + side].update(
                pixel_x=x + direction * 61 * math.sin(2.52 * u), pixel_y=y + 61 * math.cos(2.52 * u)
            )
        return rows
    top = 195 + 89 * u
    xy = [(130, top)] * 5
    for x, y in (
        (175, top),
        (175 + 72 * u, (top + 333) / 2),
        (175, 333),
        (326, 239 + 45 * u),
        (436, 275 + 25 * u),
        (548, 323),
    ):
        xy.extend([(x - 8, y - 3), (x + 8, y + 3)])
    return [dict(keypoints=[dict(pixel_x=x, pixel_y=y, vis=1.0) for x, y in xy])]
