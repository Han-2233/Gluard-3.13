"""Synthetic COCO tracks; no videos, accounts, camera or network required."""
import itertools
import random
import unittest
from unittest.mock import patch

import numpy as np

from core.crossing_tracker import CrossingTracker, assign
from core.pipeline import Pipeline
from test_motion36 import pose


def scene(offset, t=0, turn=False, merge=False, third=False, shirts=True):
    x = -abs(offset) if turn else offset
    rows = [pose(t, 315+x), pose(t, 315-x, "lateral")]
    frame = np.zeros((480, 1900, 3), np.uint8)
    if shirts:
        for r, color in zip(rows, [(10, 30, 221), (210, 23, 24)]):
            x0 = round(r["bbox"][0]+170)
            frame[170:240, x0-25:x0+25] = color
    if merge:
        rows = [pose(t, 315)]
    if third:
        rows.append(pose(t, 1240))
    return rows, frame if shirts else None


def pipeline():
    with patch("core.pipeline.PoseEstimator"), patch("core.pipeline.FaceRecognizer"), \
            patch("core.pipeline.VideoIngest") as video:
        video.return_value.get_frame_size.return_value = (1900, 480)
        p = Pipeline()
    p._session_start = 0.
    p.binder.load_user_cache([dict(id=i, name="demo", weight_kg=w)
                              for i,w in enumerate((60.,90.,75.),1)])
    return p


class CrossingTests(unittest.TestCase):
    def test_assignment_matches_exhaustive(self):
        rng = random.Random(382)
        for n, m in itertools.product(range(1,5), range(5)):
            cost = [[rng.random()*1.4 for _ in range(m)] for _ in range(n)]
            out = assign(cost)
            self.assertEqual(len(set(out.values())),len(out))
            best = min(sum(cost[i][j] if j<m else 1 for i,j in enumerate(js))
                       for js in itertools.permutations(range(m+n),n))
            self.assertAlmostEqual(sum(cost[i][j] for i,j in out.items())+n-len(out),best)

    def test_cross_turn_or_disappear(self):
        for turn, shirts, mode in itertools.product([False,True],[False,True],["one","none","two"]):
            if turn and not shirts:
                continue  # indistinguishable turn with no evidence
            with self.subTest(turn=turn,shirts=shirts,mode=mode):
                tracker = CrossingTracker()
                for i in range(41):
                    x = (i-20)*15
                    close = abs(x) <= 15
                    rows, img = scene(x,turn=turn,shirts=shirts,merge=close and mode=="one")
                    if close and mode=="none":
                        rows = []
                    result = tracker.update(rows[::-1] if i%2 else rows,ts=i/12,frame=img)
                    if i == 0:
                        ids = [r["track_id"] for r in result]
                    self.assertEqual([r["track_id"] for r in result],ids,i)
                    if close:
                        self.assertTrue(all(r["ambiguous"] for r in result),i)
                    if abs(x)>75:
                        self.assertTrue(all(not r["age"] and not r["ambiguous"] for r in result),i)
                        self.assertEqual(result[0]["bbox"][0],465+(-abs(x) if turn else x),i)

    def test_single_frame_is_not_a_personal_record(self):
        p = pipeline()
        for i in range(12):
            tr = p.tracker.update([pose(0)] + ([pose(0,620)] if i==5 else []))
            out = p.analyze_tracked(tr,i/10)
            self.assertEqual(len(out["persons"]), int(i>0))
        self.assertEqual(len(p._analyzers),1)

    def test_long_ambiguous_reentry_does_not_inherit_weight(self):
        p = pipeline()
        for i in range(25):
            x = max(-260,min(260,(i-12)*20))
            rows,img = scene(x,merge=8<=i<=16,shirts=False)
            tr = p.tracker.update(rows,ts=i/12,frame=img)
            if i == 1:
                old = {q["track_id"] for q in tr}
                for j,q in enumerate(tr):
                    p.binder._bind_user(q["track_id"], j+1)
            r = p.analyze_tracked(tr,i/12)
        self.assertEqual(len(r["persons"]),2)
        for q in r["persons"]:
            self.assertNotIn(q["track_id"],old)
            self.assertIsNone(q["user_id"])
            self.assertEqual(q["calories"],0.)
        for tid in old:
            self.assertIsNone(p.binder.get_binding(tid)["user_id"])

    def test_two_exercisers_and_unaffected_bystander(self):
        p = pipeline()
        frozen = {}
        for i in range(151):
            t = i/15
            x = max(-300,min(300,(i-75)*15))
            rows,img = scene(x,t,merge=abs(x)<=15,third=True)
            tr = p.tracker.update(rows[::-1] if i%2 else rows,ts=t,frame=img)
            if i==2:
                for j,q in enumerate(tr):
                    p.binder._bind_user(q["track_id"],j+1)
            r = p.analyze_tracked(tr,t)
            if 74<=i<=76:
                self.assertEqual([q["user_id"] for q in r["persons"]],[3])
                balances = {k:(v.seconds,v.reps,v.kcal) for k,v in p._entries.items() if k[1]!=3}
                if frozen:
                    self.assertEqual(frozen,balances)
                frozen = balances
        self.assertTrue(frozen)
        a,b,c = r["persons"]
        self.assertEqual([a["user_id"],b["user_id"],c["user_id"]],[1,2,3])
        self.assertGreater(a["bbox"][0],b["bbox"][0])
        for q,kg,label in zip((a,b,c),(60,90,75),("overhead","lateral","overhead")):
            self.assertEqual(set(q["motion"]["counts"]), {label})
            self.assertGreaterEqual(q["motion"]["counts"][label],3)
            self.assertAlmostEqual(q["calories"],kg*q["motion"]["active_kcal_per_kg"],places=5)
        self.assertEqual(c["motion"]["total_reps"],5)
        self.assertAlmostEqual(r["room"]["total_calories"],sum(v.kcal for v in p._entries.values()),places=5)

    def test_similar_shirts_after_merge_require_new_ids(self):
        tracker = CrossingTracker()
        for i in range(41):
            x = (i-20)*15
            rows, img = scene(x, turn=True, merge=abs(x)<=15)
            img[:] = (90, 118, 79)
            out = tracker.update(rows, ts=i/12, frame=img)
            if i == 2:
                initial = {q["track_id"] for q in out}
        self.assertEqual(len(out), 2)
        self.assertTrue(all(q["confirmed"] and q["track_id"] not in initial for q in out))

    def test_stall_and_reset(self):
        t = CrossingTracker()
        tr = t.update([pose(0)],ts=1)
        k = tr[0]["track_id"]
        t.update([pose(0)],ts=1.1)
        self.assertNotEqual(t.update([pose(0)],ts=3)[0]["track_id"],k)
        t.reset()
        self.assertEqual(t.update([],ts=0),[])


if __name__ == "__main__":
    unittest.main()
