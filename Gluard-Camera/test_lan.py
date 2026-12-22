"""Offline tests. No real camera connection and no persistent exercise log."""

import threading
from unittest import TestCase
from unittest.mock import patch, Mock
import numpy as np

from capture import Stream, CAMERAS
from phone_usb import CAMERAS as PHONE
from rtsp_camera import LAN, View, LanCamera
from samples import scene


class LanTests(TestCase):
    def test_source_options(self):
        self.assertIn(LAN, CAMERAS)
        self.assertNotIn(LAN, PHONE)
        self.assertEqual(list(CAMERAS)[:-1], list(PHONE))

    def test_native_crop_and_bounds(self):
        frame = np.zeros((2160, 3840, 3), dtype=np.uint8)
        view = View().focus(2)
        self.assertEqual(view.crop(frame).shape[:2], (1080, 1920))
        self.assertTrue(np.shares_memory(frame, view.crop(frame)))
        edge = view.focus(5).move(99, -99)
        self.assertEqual(edge, View(4, 0.75, 0))
        frame[0, 2880] = 23
        self.assertEqual(edge.crop(frame)[0, 0, 1], 23)
        self.assertEqual(edge.focus(1), View())

    def test_wheel_anchor(self):
        p = View().focus(2, 0.3, 0.8).focus(3, 0.3, 0.8)
        self.assertAlmostEqual(p.x + 0.3 / p.zoom, 0.3)
        self.assertAlmostEqual(p.y + 0.8 / p.zoom, 0.8)

    def test_pan_does_not_credit_or_erase(self):
        a = Stream(LAN, 68, "auto", False)
        for i in range(90):
            result = a.process(i / 15, scene(10 + min(i / 15, 4.5)), View())
        prev = result["energy"]["active_kcal"]
        counts = dict(result["counts"])
        self.assertGreater(prev, 0)
        for i in range(45):
            v = View().focus(2).move(i / 300, 0)
            r = a.process(6 + i / 15, scene(10 + i / 15), v)
            self.assertEqual(r["quality"], "paused")
            self.assertEqual(r["counts"], counts)
            self.assertEqual(r["energy"]["active_kcal"], prev)
        r = a.process(9.5, [], v)
        self.assertNotEqual(r["label"], "调整画面")
        self.assertEqual(r["energy"]["active_kcal"], prev)

    def test_network_failure_is_redacted(self):
        with patch(
            "rtsp_camera.cv.VideoCapture", side_effect=Exception("private-placeholder")
        ):
            c = LanCamera("private-placeholder", threading.Event())
            try:
                with self.assertRaises(RuntimeError) as err:
                    c.read()
                self.assertNotIn("private-placeholder", str(err.exception))
                self.assertNotIn("rtsp://", str(err.exception))
            finally:
                c.release()

    def test_latest_frame_and_disconnect(self):
        backend = Mock()
        backend.read.side_effect = [(True, 12), (True, 13), (False, None)]
        with patch("rtsp_camera.cv.VideoCapture", return_value=backend):
            c = LanCamera("dummy", threading.Event())
            self.assertTrue(c.finished.wait(2))
            self.assertEqual(c.read(), (True, 13))
            with self.assertRaisesRegex(RuntimeError, "中断"):
                c.read()
            c.release()
            backend.release.assert_called_once()

    def test_inference_uses_original_crop(self):
        bounds = []
        frame = np.zeros((2160, 3840, 3), np.uint8)
        camera = Mock(fps=15)
        camera.read.side_effect = [(True, frame), (False, None)]
        s = Stream(LAN, 60, "auto", False)
        s.view = View().focus(2)
        s.target = (2048, 1200)

        def fake_infer(net, image):
            bounds.append(image.shape[:2])
            return []

        with (
            patch("capture.LanCamera", return_value=camera),
            patch("capture.load"),
            patch("capture.pose.infer", side_effect=fake_infer),
        ):
            s.run()
        self.assertEqual(bounds, [(1080, 1920)])
        self.assertEqual(s.latest.get_nowait()[0].shape[:2], (1152, 2048))
        self.assertEqual(s.native, (3840, 2160))
        camera.release.assert_called_once()
