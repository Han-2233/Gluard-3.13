"""Offline V2 integration checks. In-memory SQLite, no camera, no member files."""

import json
import math
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
import models
from core.pipeline import Pipeline
from core.gluard36.adapter import profile


def pose(t, x=0, kind="overhead"):
    # Two-second cycles. Synthetic 17-point COCO, with original V2 xywh boxes.
    q = [(320, 116)] * 5 + [
        (285, 162),
        (355, 162),
        (285, 217),
        (355, 217),
        (285, 272),
        (355, 272),
        (301, 262),
        (339, 262),
        (301, 336),
        (339, 336),
        (301, 412),
        (339, 412),
    ]
    f = (1 - math.cos(math.pi * t)) * 0.5
    angle = 0.1 + f * (2.68 if kind == "overhead" else 1.46)
    for j, d in enumerate((-1, 1)):
        for k, length in [(7, 55), (9, 110)]:
            q[j + k] = (
                320 + d * (35 + length * math.sin(angle)),
                162 + length * math.cos(angle),
            )
    return dict(
        bbox=[150 + x, 40, 340, 410],
        conf=0.99,
        keypoints=[
            dict(id=i, pixel_x=u + x, pixel_y=v, vis=1.0) for i, (u, v) in enumerate(q)
        ],
    )


class IntegratedMotion(unittest.TestCase):
    def setUp(self):
        self.db = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        database.Base.metadata.create_all(self.db)
        self.factory = sessionmaker(bind=self.db)
        self.addCleanup(self.db.dispose)
        self.enter = patch("database.SessionLocal", self.factory)
        self.enter.start()
        self.addCleanup(self.enter.stop)
        with (
            patch("core.pipeline.PoseEstimator"),
            patch("core.pipeline.FaceRecognizer"),
            patch("core.pipeline.VideoIngest") as vi,
        ):
            vi.return_value.get_frame_size.return_value = (1280, 720)
            self.p = Pipeline()
        self.p._session_start = self.p._flush_ts = 0.0
        with self.factory() as db:
            db.add_all(
                [
                    models.UserProfile(id=k, name="Test", weight_kg=kg)
                    for k, kg in [(1, 60.0), (2, 90.0)]
                ]
            )
            db.commit()
        self.p.binder.load_user_cache(
            [dict(id=i, name="Test", weight_kg=w) for i, w in ((1, 60.0), (2, 90.0))]
        )

    def frame(self, i, rows, bind=True):
        tracked = self.p.tracker.update(rows)
        if bind and i == 0:
            for j, tr in enumerate(tracked):
                self.p.binder._bind_user(tr["track_id"], j + 1)
        return self.p.analyze_tracked(tracked, i / 15)

    def test_distinct_members_reordered_detections(self):
        for i in range(91):
            rows = [pose(i / 15), pose(i / 15, 550, "lateral")]
            r = self.frame(i, rows[::-1] if i % 2 else rows)
        people = r["persons"]
        self.assertEqual(
            [q["motion"]["counts"] for q in people], [{"overhead": 3}, {"lateral": 3}]
        )
        self.assertEqual([q["user_id"] for q in people], [1, 2])
        self.assertAlmostEqual(
            sum(q["calories"] for q in people), r["room"]["total_calories"], places=5
        )
        json.dumps(r, allow_nan=False)

    def test_mass_scaling_and_stale_boxes(self):
        for i in range(35):
            r = self.frame(i, [pose(i / 15), pose(i / 15, 550)])
        a, b = r["persons"]
        self.assertGreater(a["calories"], 0)
        self.assertAlmostEqual(b["calories"], 1.5 * a["calories"], places=5)
        prev = r["room"]["total_calories"]
        for i in range(35, 54):
            r = self.frame(i, [])
            self.assertEqual(r["persons"], [])
            self.assertEqual(prev, r["room"]["total_calories"])
        self.assertFalse(self.p._analyzers)
        self.assertTrue(self.p._flush_to_db(r))
        with self.factory() as db:
            self.assertEqual(db.query(models.ExerciseRecord).count(), 2)

    def test_per_action_storage_and_commit_retry(self):
        for i in range(92):
            r = self.frame(i, [pose(i / 15, 0, "overhead" if i < 60 else "lateral")])
        factory = self.factory

        def fail():
            db = factory()

            def rollback():
                raise RuntimeError("simulated write failure")

            db.commit = rollback
            return db

        with (
            self.assertLogs("core.pipeline", level="ERROR"),
            patch("database.SessionLocal", fail),
        ):
            self.assertFalse(self.p._flush_to_db(r))
        self.assertTrue(self.p._entries)
        self.assertTrue(self.p._pos_buffer)
        self.assertTrue(self.p._flush_to_db(r))
        self.assertTrue(self.p._flush_to_db(r))
        with factory() as db:
            actions = db.query(models.ExerciseRecord).all()
            self.assertEqual(
                {q.exercise_type: q.rep_count for q in actions},
                {"overhead": 2, "lateral": 1},
            )
            self.assertAlmostEqual(
                sum(q.calories_burned for q in actions),
                r["room"]["total_calories"],
                places=5,
            )
            self.assertAlmostEqual(
                sum(q.duration_sec for q in actions),
                r["persons"][0]["motion"]["covered_s"],
                places=3,
            )
            self.assertGreater(db.query(models.PositionSample).count(), 0)

    def test_unknown_mass_is_not_personal_energy(self):
        for i in range(35):
            r = self.frame(i, [pose(i / 15)], False)
        p = r["persons"][0]
        self.assertEqual(p["motion"]["counts"], {"overhead": 1})
        self.assertEqual(p["motion"]["weight_basis"], "missing")
        self.assertGreater(p["motion"]["active_kcal_per_kg"], 0)
        self.assertEqual(p["calories"], 0)
        for bad in (None, 0, -1, float("nan"), 550, "60"):
            self.assertIsNone(profile(dict(user_id=4, weight_kg=bad))[2])
        self.assertIsNone(profile(dict(guest_id=5, weight_kg=70))[2])

    def test_handoff_and_reset(self):
        for i in range(45):
            r = self.frame(i, [pose(i / 15)])
        person = r["persons"][0]
        self.assertEqual(person["motion"]["total_reps"], 1)
        self.p.binder._bind_user(person["track_id"], 2)
        r = self.frame(45, [pose(3)])
        self.assertEqual(r["persons"][0]["motion"]["total_reps"], 0)
        self.assertEqual(r["persons"][0]["calories"], 0.0)
        self.p.reset_session()
        self.assertFalse(self.p._analyzers)
        self.assertEqual(self.p._session_kcal, 0.0)
        with self.factory() as db:
            self.assertEqual(db.query(models.ExerciseRecord).one().user_id, 1)

    def test_displaced_track_restarts_without_stale_weight(self):
        self.p.binder._bind_user(9, 1)
        for i in range(8):
            det = dict(pose(0, 650 if i else 0), track_id=9, age=0)
            r = self.p.analyze_tracked([det], i * 0.1)
        self.assertEqual(len(r["persons"]), 1)
        person = r["persons"][0]
        self.assertIsNone(person["user_id"])
        self.assertEqual(person["motion"]["weight_basis"], "missing")
        self.assertFalse(self.p._analyzers[9].workout.meter.locked)

    def test_pending_never_reverses_or_persists(self):
        prev = 0.0
        pending = False
        for i in range(51):
            r = self.frame(i, [pose(i / 15)] if i < 47 else [])
            self.assertGreaterEqual(r["room"]["total_calories"], prev)
            prev = r["room"]["total_calories"]
            pending |= any(q["motion"]["pending_kcal"] > 0 for q in r["persons"])
        self.assertTrue(pending)
        self.p._flush_to_db(r)
        with self.factory() as db:
            a = db.query(models.ExerciseRecord).one()
            self.assertEqual(a.rep_count, 1)
            self.assertAlmostEqual(a.calories_burned, prev, places=5)


if __name__ == "__main__":
    unittest.main()
