"""Sparse pose regressions for V2. No video or database fixtures required."""

from types import SimpleNamespace
from unittest import TestCase
from core.gluard36.camera_cycles import SeatedReturn, FrontSupport
from core.gluard36.engine import Session, Frame
from core.gluard36.motion36 import MovingArms
from core.gluard36.workout import Workout
from test_motion36 import pose
from unittest.mock import patch


def seated(t, flat=False):
    return SimpleNamespace(
        t=t,
        s=(205, 198) if flat else (100, 100),
        h=(100, 200),
        f=(10, 200),
        L=100,
        vertical=0.02 if flat else 1,
        leg=90,
        relkn=-0.51,
        relfoot=0,
        load=False,
        ready=False,
        floor=False,
    )


def support(low=False, hidden=False):
    xy = (
        [(80, 144), (120, 144), (33, 135), (167, 135), (49, 178), (151, 178)]
        if low
        else [(80, 38), (120, 38), (65, 90), (135, 90), (50, 148), (150, 148)]
    )
    pts = [
        dict(pixel_x=x, pixel_y=y, vis=1 if 5 <= i <= 10 else 0)
        for i, (x, y) in enumerate([(0, 0)] * 5 + xy + [(0, 0)] * 6)
    ]
    if hidden:
        pts[10]["vis"] = 0
    return dict(keypoints=pts, bbox=(0, 28, 200, 200) if low else (10, 0, 190, 200))


class SparseReps(TestCase):
    def test_seated_needs_kinematic_evidence(self):
        z = SeatedReturn()
        for i in range(17):
            v = seated(i / 10)
            if 4 <= i <= 9:
                v.vertical = 0.39
            self.assertIsNone(z.observe(v.t, v, 270 if 4 <= i <= 9 else 160))

    def test_seated_confirm_short_loss_only(self):
        for gap, count in ((0.53, 1), (0.61, 0)):
            z = SeatedReturn()
            z.observe(0, seated(0), 170)
            z.observe(0.2, None, 0)
            events = []
            for j in range(7):
                t = gap + j * 0.1
                r = z.observe(t, seated(t, j < 3), 260 if j < 3 else 170)
                if r and r["event"]:
                    events.append(r["event"])
            self.assertEqual(events, ["situp"] * count)

    def test_inclined_start_cannot_finish_partial_return(self):
        z = SeatedReturn()
        for i in range(16):
            t = i * 0.1
            v = seated(t, 3 <= i <= 8)
            if i < 3 or i > 8:
                v.vertical = 0.69
                v.f = (-10, 200)
            r = z.observe(t, v, 250 if 3 <= i <= 8 else 160)
            self.assertFalse(r and r["event"])

    def test_one_wrist_can_only_confirm_second_high(self):
        for first, second, gap, expected in (
            (False, True, 0.13, 1),
            (True, True, 0.13, 0),
            (False, True, 0.35, 0),
        ):
            z = FrontSupport()
            records = [
                z.observe(t, row)
                for t, row in (
                    (0, support()),
                    (0.28, support(True)),
                    (0.59, support(hidden=first)),
                    (0.59 + gap, support(hidden=second)),
                )
            ]
            self.assertEqual(sum(bool(r and r["event"]) for r in records), expected)

    def test_no_arm_event_while_tucking(self):
        arm = MovingArms()
        for i in range(32):
            row = pose(i / 15, 6 * i)
            for k, y in [(13, 211), (14, 211), (15, 269), (16, 269)]:
                row["keypoints"][k]["pixel_y"] = y
            self.assertIsNone(arm.feed(i / 15, [row], dict(action="move", event=None)))

    def test_jack_torso_scale_and_side_step(self):
        for positions, count in (((60, 140), 1), ((80, 160), 0)):
            s = Session()
            total = 0
            for j in range(10):
                opened = 3 <= j <= 5
                feet = positions if opened else (80, 120)
                length = 116 if opened else 100
                f = Frame(
                    j / 10,
                    100,
                    200,
                    length,
                    (0.7, 0.7) if opened else (-0.7, -0.7),
                    legs=True,
                    knees=(175, 175),
                    feet=(feet[1] - feet[0]) / length,
                    foot_x=feet,
                )
                s.q.append(f)
                r = s._jack(f)
                total += int(bool(r and r.get("event")))
            self.assertEqual(total, count)

    def test_reacquire_cannot_complete_squat_on_its_own(self):
        w = Workout(60)
        w.push(0, [pose(0)])
        s = w.squats
        s.bottom = 0.1
        s.start = 0.0
        s.last = 0.1
        s.home_hits = 1
        with patch.object(
            w.core,
            "push",
            return_value=dict(
                action="reacquire", event=None, quality="paused", phase="", detail=""
            ),
        ):
            r = w.push(0.2, [pose(0)])
        self.assertIs(w.squats, s)
        self.assertEqual(s.home_hits, 0)
        self.assertFalse(r["counts"])
        self.assertEqual(r["energy"]["active_kcal"], 0)
        w.push(0.3, [pose(0)], paused=True)
        self.assertIsNone(w.squats.bottom)
