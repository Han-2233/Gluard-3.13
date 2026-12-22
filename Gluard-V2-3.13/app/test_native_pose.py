"""No network, camera credentials, GPU or database required."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock
import numpy as np
from core.video_ingest import VideoIngest
from core.native_pose import Detail, for_preview
from core.pose_estimator import PoseEstimator
from core.pose_recovery import Recovery
from test_motion36 import pose
from test_crossing38 import pipeline


class NativeFeed(TestCase):
    def test_pair_and_channel_order(self):
        c=VideoIngest('test')
        self.assertIsNone(c.get_latest_pair())
        rgb=np.full((72,128,3),[24,53,200],dtype=np.uint8)
        bgr=rgb[:,:,::-1].copy()
        c._frame_queue=[bgr]
        self.assertIsNone(c.get_latest_pair())
        c._native_queue=[rgb]
        small,full,is_rgb=c.get_latest_pair()
        self.assertIs(small,bgr)
        self.assertIs(full,rgb)
        self.assertTrue(is_rgb)
        p=PoseEstimator.__new__(PoseEstimator)
        p.img_size=960
        p.input_hw=(544,960)
        np.testing.assert_array_equal(p._preprocess(bgr)[0],p._preprocess(rgb,rgb=True)[0])

    def test_display_is_separate(self):
        p=pose(0)
        shown=for_preview(dict(persons=[p]),(2160,3840,3),(480,640,3))
        self.assertEqual(shown['persons'][0]['bbox'],[25,9,57,91])
        self.assertEqual(p['bbox'],[150,40,340,410])
        self.assertEqual(p['keypoints'][5]['pixel_x'],285)
        self.assertEqual(shown['persons'][0]['keypoints'][5]['pixel_x'],48)

    def test_saved_coordinates_use_sensor_scale(self):
        p=pipeline()
        p._maybe_sample_position(1,[960,540,1920,1080],dict(user_id=2),10,(3840,2160))
        self.assertEqual([p._pos_buffer[-1][k] for k in ('x','y','w','h')],[.5]*4)

    def test_crop_recovers_joint_without_duplicate(self):
        f=np.zeros((2160,3840,3),np.uint8)
        d=Detail(960,544)
        r=pose(0,500)
        r["keypoints"][9]["vis"]=.12
        def detect(crop):
            self.assertTrue(np.shares_memory(f,crop))
            offset=crop.ctypes.data-f.ctypes.data
            top,rem=divmod(offset,f.strides[0])
            left=rem//3
            q=deepcopy(r)
            q['bbox'][0]-=left
            q['bbox'][1]-=top
            for k in q['keypoints']:
                k['pixel_x']-=left
                k['pixel_y']-=top
            q['keypoints'][9].update(vis=.95,pixel_y=280-top)
            return [q]
        out=d.refine(f,[r],detect,1.,.01)
        self.assertEqual(len(out),1)
        self.assertEqual(out[0]['bbox'],r['bbox'])
        self.assertEqual(out[0]['keypoints'][9]['pixel_y'],280)
        self.assertEqual(r['keypoints'][9]['vis'],.12)
        d.refine(f,[r],detect,1.06,.01)
        self.assertEqual((d.tries,d.accepted),(1,1))

    def test_crossing_and_load_guard(self):
        f=np.zeros((1080,1920,3),np.uint8)
        d=Detail(960,544)
        fail=Mock(side_effect=AssertionError('unexpected crop'))
        rows=[pose(0),pose(0,30)]
        for q in rows:q['keypoints'][9]['vis']=.2
        self.assertIs(d.refine(f,rows,fail,1,.01),rows)
        d.refine(f,rows[:1],fail,2,.05)
        self.assertEqual((d.unsafe,d.busy),(2,1))
        fail.assert_not_called()

    def test_native_path_uses_single_recovery_pass(self):
        p=PoseEstimator.__new__(PoseEstimator)
        p.recovery=Recovery()
        p.detail=Mock()
        f=np.zeros((1080,1920,3),np.uint8)
        p.recovery.infer(f,lambda _: [pose(0)],0)
        p.detect=Mock(return_value=[])
        from unittest.mock import patch
        with patch("core.pose_estimator.time.monotonic",return_value=.1):
            p.estimate(f,rgb=True,refine=True)
        self.assertEqual(p.detect.call_count,2)
        self.assertIs(p.detect.call_args_list[0].args[0],f)
        self.assertTrue(all(c.kwargs["rgb"] for c in p.detect.call_args_list))
        p.detail.refine.assert_not_called()


    def test_pipeline_keeps_original_until_broadcast(self):
        import time
        p=pipeline()
        small=np.zeros((270,480,3),np.uint8)
        full=np.zeros((1080,1920,3),np.uint8)
        p.video_ingest.get_latest_pair.return_value=(small,full,True)
        p.pose_estimator.estimate.return_value=[pose(0)]
        p.tracker=Mock()
        p.tracker.update.return_value=[]
        p.analyze_tracked=Mock(return_value=dict(timestamp=time.time(),
                                            persons=[dict(pose(0),track_id=1)]))
        p._is_mjpeg_backend=lambda:False
        p._flush_ts=time.time()
        p._running=True
        def finished(packet):
            p._running=False
        p._push_broadcast=finished
        p._process_loop()
        self.assertIs(p.pose_estimator.estimate.call_args.args[0],full)
        self.assertTrue(p.pose_estimator.estimate.call_args.kwargs["rgb"])
        self.assertTrue(p.pose_estimator.estimate.call_args.kwargs["refine"])
        self.assertEqual(p.analyze_tracked.call_args.kwargs["image_size"],(1920,1080))
        self.assertIs(p.tracker.update.call_args.kwargs["frame"],full)
        self.assertEqual(p.get_latest_result()["persons"][0]["bbox"][2],85)
        self.assertEqual(p._snapshot[3]["persons"][0]["bbox"][2],340)
        self.assertEqual(p._latest_annotated.shape,small.shape)

    def test_identity_uses_matching_original_and_rejects_ambiguous(self):
        import time
        p=pipeline()
        original=np.zeros((2160,3840,3),np.uint8)
        safe=dict(pose(0),identity_safe=True)
        other=dict(pose(0,510),identity_safe=False)
        p._snapshot=(None,original,True,dict(timestamp=time.time(),persons=[safe,other]))
        p.binder=Mock()
        p._identity_stop=Mock()
        p._identity_stop.is_set.side_effect=[False,False,True]
        p._identity_loop()
        args=p.binder.process.call_args
        self.assertIs(args.args[0],original)
        self.assertEqual(args.args[1],[safe])
        self.assertTrue(args.kwargs["frame_is_rgb"])
        p.video_ingest.get_latest_native.assert_not_called()
