"""Regressions for the floor transition, identity protection, conflicts and billing."""

from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import csv
import numpy as np
from activity_log import Recorder
from samples import sample
from test_squat_cycle import squat
from workout import Workout, accept
from camera_cycles import FrontSupport
from pose import LocalPose
from energy import Meter
from capture import Stream
from rtsp_camera import LAN
from math import radians


def pts(row):
    return [
        dict(
            keypoints=[
                dict(
                    pixel_x=(q or (0, 0))[0],
                    pixel_y=(q or (0, 0))[1],
                    vis=1.0 if q else 0,
                )
                for q in [None] * 5 + row
            ]
        )
    ]


# Two approximate torso configurations reconstructed from the displayed skeleton.
f1 = [
    (837, 697),
    (911, 706),
    (787, 756),
    None,
    (763, 802),
    None,
    (824, 753),
    (857, 748),
    (817, 920),
    (753, 913),
    (829, 1094),
    (661, 1061),
]
f2 = [
    (812, 725),
    (917, 701),
    (718, 900),
    (893, 824),
    (665, 1026),
    (837, 867),
    (783, 881),
    (863, 865),
    (722, 930),
    (867, 930),
    (668, 1068),
    (863, 1074),
]


def box(rows, x=0):
    rows[0]["bbox"] = (x, 0, x + 210, 350)
    rows[0]["confidence"] = 0.91
    return rows


def arms(extended):
    if extended:
        xy = [(80, 38), (120, 38), (65, 90), (135, 90), (50, 148), (150, 148)]
        bbox = (10, 0, 190, 200)
    else:
        xy = [(80, 144), (120, 144), (33, 135), (167, 135), (49, 178), (151, 178)]
        bbox = (0, 28, 200, 200)
    return dict(pts(xy + [None] * 6)[0], bbox=bbox)


class Continuity(TestCase):
    def test_recorded_release_and_next_rep(self):
        for src in [LAN, "手机超广角", "video.mp4"]:
            for roll in (0, 11, -11):
                s = Stream(src, 70, "auto", False)
                s.filter.roll = radians(roll)
                s.process(0, pts(f1))
                r = s.process(0.078, pts(f2))
                self.assertEqual(r["action"], "reacquire")
                self.assertFalse(s.recheck.is_set() or r["energy"]["locked"])
                self.assertFalse(r["event"])
                r = s.process(0.15, pts(f2))
                self.assertNotEqual(r["action"], "reacquire")
                for i in range(46):
                    p = sample(max(0, min(1, (i - 8) / 22)), "jack")
                    # Put the synthetic person at the recorded location, not across the room.
                    for q in p[0]["keypoints"]:
                        q["pixel_x"] += 720
                        q["pixel_y"] += 690
                    r = s.process(0.22 + i / 15, p)
                self.assertEqual(r["counts"], {"jumping_jack": 1})
                self.assertGreater(r["energy"]["active_kcal"], 0)

    def test_previous_counts_survive_repeated_scale_changes(self):
        s = Stream(LAN, 70, "auto", False)
        for i in range(46):
            r = s.process(i / 15, box(sample(min(1, i / 30), "jack")))
        self.assertEqual(r["counts"], {"jumping_jack": 1})
        old = r["energy"]["active_kcal"]
        for i in range(60):
            r = s.process((46 + i) / 15, box(pts(f1 if i % 2 else f2)))
            self.assertFalse(s.recheck.is_set())
            self.assertEqual(r["energy"]["active_kcal"], old)
            self.assertEqual(r["counts"], {"jumping_jack": 1})

    def test_spurious_box_and_real_displacement(self):
        s = Stream(LAN, 70, "auto", False)
        for i, x in enumerate([0, 0, 450, 450, 0, 0]):
            r = s.process(i / 10, box(sample(0), x))
            self.assertFalse(s.recheck.is_set())
        for i in range(6, 15):
            r = s.process(i / 10, box(sample(0), 450))
        self.assertTrue(s.recheck.is_set())
        self.assertTrue(r["energy"]["locked"])

    def test_verified_id_change_protected(self):
        s = Stream(LAN, 70, "auto", False)
        for i in range(4):
            r = s.process(i / 10, [dict(box(sample(0))[0], track_id=i // 2)])
        self.assertTrue(r["energy"]["locked"])
        self.assertEqual(r["counts"], {})

    def test_pause_multiple_and_stale(self):
        for bad in ("paused", "multiple", "stale"):
            s = Stream(LAN, 70, "auto", False)
            for i in range(45):
                p = box(sample(min(i / 35, 1), "jack"))
                if i == 21:
                    if bad == "multiple":
                        p *= 2
                    if bad == "stale":
                        p[0]["fresh"] = False
                    if bad == "paused":
                        s.paused.set()
                if i == 27:
                    s.paused.clear()
                r = s.process(i / 15, p)
            self.assertEqual(r["counts"], {})
            self.assertFalse(s.recheck.is_set())

    def test_slow_count_and_csv(self):
        with TemporaryDirectory() as folder:
            w = Workout(70, "squat")
            recorder = Recorder(folder, "check")
            for i in range(165):
                r = w.push(i / 15, squat(min(1, i / 150)))
                recorder.add(r, (70, False))
            self.assertEqual(r["counts"], {"squat": 1})
            self.assertEqual(r["energy"]["active_kcal"], 0)
            with recorder.path.open(encoding="utf-8-sig") as f:
                events = [x for x in csv.DictReader(f) if x["完成动作"]]
            self.assertEqual(len(events), 1)
            self.assertIn("过长", events[0]["热量记账"])

    def test_conflict_and_refinement(self):
        a = dict(action="pushup", event="pushup", cycle_start=3)
        for b in [dict(action="move", event=None), dict(action="bike", event="bike")]:
            self.assertFalse(accept(a, b))
            self.assertEqual(a["event"], "pushup")
        self.assertTrue(accept(a, dict(action="knee_push", event="knee_push")))
        self.assertEqual(a["event"], "knee_push")
        self.assertEqual(a["cycle_start"], 3)

    def test_no_duplicate_event(self):
        w = Workout(70)
        w.push(0, sample(0))
        for t in [0.15, 0.3, 0.45]:
            r = w.finish(
                t,
                [],
                dict(action="pushup", event="pushup", cycle_start=0, quality="full"),
            )
        self.assertEqual(r["counts"], {"pushup": 1})
        self.assertAlmostEqual(r["energy"]["covered_s"], 0.15)

    def test_billing_excludes_hidden_intervals(self):
        m = Meter(70)
        for i in range(10):
            e = m.push(
                i / 10,
                dict(
                    event="pushup" if i == 9 else None,
                    cycle_start=0,
                    quality="paused" if 3 <= i <= 5 else "upper",
                    action="empty" if 3 <= i <= 5 else "pushup",
                    camera_cycle=True,
                ),
            )
        self.assertAlmostEqual(e["covered_s"], 0.5)

    def test_front_support_needs_low_and_return(self):
        for seq, count in [
            ([1, 1, 0, 0, 1, 1, 1], 1),
            ([1, 1, 1, 1], 0),
            ([0, 0, 1, 1], 0),
            ([1, 1, 0, 0], 0),
        ]:
            a = FrontSupport()
            result = [a.observe(i * 0.2, arms(x)) for i, x in enumerate(seq)]
            self.assertEqual(sum(bool(r and r["event"]) for r in result), count)

    def test_lost_support_never_completes(self):
        a = FrontSupport()
        for t, p in [
            (0, arms(1)),
            (0.35, arms(0)),
            (0.6, None),
            (1, None),
            (1.1, arms(1)),
            (1.2, arms(1)),
        ]:
            r = a.observe(t, p)
            self.assertFalse(r and r["event"])

    def test_roi_restores_image_coordinates_and_expires(self):
        f = np.zeros((480, 640, 3), np.uint8)
        local = LocalPose()
        first = dict(bbox=(240, 190, 340, 290), confidence=0.9)
        near = dict(
            bbox=(42, 42, 142, 142),
            confidence=0.8,
            keypoints=[dict(pixel_x=50, pixel_y=60)],
        )
        with patch("pose.infer", side_effect=[[first], [], [near], []]) as infer:
            local.read(None, f, 0)
            retry = local.read(None, f, 0.1)
            self.assertEqual(retry[0]["bbox"], first["bbox"])
            self.assertEqual(retry[0]["keypoints"][0]["pixel_x"], 248)
            self.assertEqual(local.read(None, f, 0.60), [])
            self.assertEqual(infer.call_count, 4)
