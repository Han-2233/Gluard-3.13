"""Offline invariants for the 3.13 local motion path."""
import math
import unittest
from unittest.mock import patch
from core.camera_level import Level
from core.gluard36.sequences313 import PedalEvidence, WideStance, Pulse, Sequences, FrontReturn, SupportReturn
from core.gluard36.workout import Workout
from core.gluard36.energy import Meter
from core.crossing_tracker import CrossingTracker
from test_motion36 import pose


def body():
    return [(0.,0.)]*5+[(265.,110.),(335.,110.),(255.,164.),(345.,164.),
                         (237.,209.),(363.,209.),(280.,210.),(320.,210.),
                         (280.,278.),(320.,278.),(280.,350.),(320.,350.)]


class Motion313(unittest.TestCase):
    def test_calibration_recovers_from_startup_then_ignores_noise(self):
        level=Level()
        with patch("core.camera_level.vertical_angle",side_effect=[0,0,0,13,12,12,13,7,13]):
            for i in range(10):level.observe(None)
            self.assertEqual(level.angle,0)
            for i in range(18):level.observe(None)
            self.assertAlmostEqual(math.degrees(level.angle),12.5)

    def test_rapid_small_bounces_and_stationary_negatives(self):
        for pattern in ("bounce","still","wave","walk"):
            detector=Pulse()
            events=[]
            for i in range(61):
                t=i/15
                d=8*(1-math.cos(4*math.pi*t)) if pattern in ("bounce","walk") else 0
                p=[(x,y-d) for x,y in body()]
                for j in (9,10):
                    p[j]=(p[j][0],p[j][1]-(d if pattern!="wave" else 21*math.sin(6*t)))
                if pattern=="walk":
                    p[15]=(280,350)
                    p[16]=(320,350-2*d)
                    p[10]=(308,190-d)
                    p[9]=(292,190-d)
                result=detector.feed(t,p,(300,110-d),(300,210-d),100)
                if result is not None:events.append(result)
            if pattern=="bounce":self.assertTrue(6<=len(events)<=8)
            else:self.assertEqual(events,[])

    def test_wide_stance_one_per_return(self):
        m=WideStance()
        hits=[]
        for i in range(34):
            p=body()
            p[15],p[16]=(210,350),(390,350)
            if i<28:
                p[11:15]=[(228,243),(268,243),(200,290),(328,295)]
                h=(248,243)
            else:
                p[13],p[14]=(245,280),(355,280)
                h=(300,210)
            v=m.feed(i/15,p,(h[0],h[1]-100),h,100)
            if v is not None:hits.append(v)
        self.assertEqual(hits,[0])

    def test_bike_requires_cyclic_leg_motion(self):
        for mode in ("cycling","static","no_grip"):
            b=PedalEvidence()
            active=[]
            for i in range(61):
                p=body()
                y=math.sin(2*math.pi*i/14)*28 if mode!="static" else 0.
                p[11]=p[12]=(300,210)
                p[13]=p[14]=(241,230+y)
                p[15]=(290,326+y)
                p[16]=None
                if mode!="no_grip":
                    p[9],p[10]=(180,196),(190,196)
                active.append(b.feed(i/15,p,(253,125),(300,210),100))
            self.assertEqual(any(active),mode=="cycling")
            self.assertFalse(any(active[:14]))

    def test_time_only_riding_counts_no_fake_revolutions(self):
        w=Workout(60)
        m=w.meter
        for i in range(21):
            r=dict(action="bike",timed_bike=True,event=None,quality="full")
            if i==10:r.update(action="paused",quality="paused")
            e=m.push(i/10,r)
        self.assertAlmostEqual(e["covered_s"],1.8)
        self.assertAlmostEqual(e["active_kcal"],1.8*5.8*60/3600)
        self.assertFalse(w.counts)

    def test_fragment_cannot_take_over_track(self):
        tracker=CrossingTracker()
        for i in range(8):
            tr=tracker.update([pose(0)],ts=i/15)
        tid=tr[0]["track_id"]
        tracker.update([],ts=.6)
        q=pose(0)
        q["bbox"]=[150,210,340,240]
        q["conf"]=.52
        for k in q["keypoints"][13:]:k["vis"]=.1
        q["_shirt"]=(220,220,220)
        tracker.tracks[0].color=(0,0,0)
        for i in range(3):tracker.update([],ts=.65+i/20)
        tr=tracker.update([q],ts=.8)
        self.assertEqual(len(tr),1)
        self.assertTrue(tr[0]["age"])
        self.assertEqual(tracker.update([pose(0)],ts=.9)[0]["track_id"],tid)

    def test_ambiguous_frame_cancels_partial_bounce(self):
        w=Workout(65)
        w.sequences.pulse.prev=(.1,.2)
        w.push(.35,[],paused=True)
        self.assertIsNone(w.sequences.pulse.prev)

    def test_front_requires_corroborated_bottom(self):
        d=FrontReturn()
        p=body()
        p[5:11]=[(250,100),(350,100),(225,160),(375,160),(200,220),(400,220)]
        p[11]=p[12]=(300,95)
        for i in range(45):
            self.assertIsNone(d.feed(i/15,p,(300,100),(300,95)))

