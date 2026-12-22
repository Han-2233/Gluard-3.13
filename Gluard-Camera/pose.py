"""Gluard_A demo.py: V2 ONNX loader and single-frame 17-point inference."""

import hashlib
import tarfile
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort


def load(path):
    if str(path).endswith(".tar.gz"):
        with tarfile.open(path) as f:
            data = f.extractfile(
                "gluard_src_pkg/app/models_data/yolo11n-pose.onnx"
            ).read()
    else:
        data = Path(path).read_bytes()
    if (
        hashlib.sha256(data).hexdigest()
        != "7003dca292a59efb87a7f1dc8adbacbb38208e4a5c3a88fb33a2f5a83e9900ef"
    ):
        raise ValueError(
            "Expected original Gluard V2 pose ONNX; verify format before adapting."
        )
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    opts.inter_op_num_threads = 1
    return ort.InferenceSession(
        data, sess_options=opts, providers=["CPUExecutionProvider"]
    )


class LocalPose:
    """Full image first. If one nearby subject vanishes, retry the last region briefly."""

    def __init__(self):
        self.last = None
        self.retry_at = 0

    def read(self, net, img, t):
        rows = infer(net, img)
        if len(rows) == 1 and rows[0].get("confidence", 0) >= 0.50:
            self.last = t, rows[0]["bbox"]
        elif len(rows) > 1:
            self.last = None
        if rows or not self.last or t - self.last[0] > 0.55 or t < self.retry_at:
            return rows
        self.retry_at = t + 0.115
        x, y, u, v = self.last[1]
        h, w = img.shape[:2]
        pad = 0.42 * max(u - x, v - y)
        a, b = max(0, int(x - pad)), max(0, int(y - pad))
        c, d = min(w, int(u + pad)), min(h, int(v + pad))
        if min(c - a, d - b) < 64 or (c - a) * (d - b) > 0.80 * w * h:
            return []
        retry = infer(net, img[b:d, a:c])
        if len(retry) != 1 or retry[0]["confidence"] < 0.55:
            return []
        row = retry[0]
        left, top, right, bottom = row["bbox"]
        if min(u, right + a) <= max(x, left + a) or min(v, bottom + b) <= max(y, top + b):
            return []
        row["bbox"] = (left + a, top + b, right + a, bottom + b)
        for k in row["keypoints"]:
            k["pixel_x"] += a
            k["pixel_y"] += b
        # A crop never prolongs its own lifetime or substitutes old coordinates.
        return retry


def infer(net, img):
    h, w = img.shape[:2]
    r = 640 / max(h, w)
    a, b = round(w * r), round(h * r)
    x, y = (640 - a) // 2, (640 - b) // 2
    square = np.full((640, 640, 3), 114, np.uint8)
    square[y : y + b, x : x + a] = cv2.resize(img, (a, b))
    blob = cv2.dnn.blobFromImage(square, 1 / 255, swapRB=True)
    out = net.run(None, {net.get_inputs()[0].name: blob})[0]
    assert out.shape[1] == 56, out.shape
    rows = out[0].T
    rows = rows[rows[:, 4] > 0.4]
    if not len(rows):
        return []
    boxes = rows[:, :4].copy()
    boxes[:, :2] -= boxes[:, 2:] / 2
    ids = cv2.dnn.NMSBoxes(boxes.tolist(), rows[:, 4].tolist(), 0.4, 0.45)
    return [
        dict(
            bbox=(
                float((boxes[i, 0] - x) / r),
                float((boxes[i, 1] - y) / r),
                float((boxes[i, 0] + boxes[i, 2] - x) / r),
                float((boxes[i, 1] + boxes[i, 3] - y) / r),
            ),
            confidence=float(rows[i, 4]),
            keypoints=[
                dict(
                    pixel_x=float((u - x) / r), pixel_y=float((v - y) / r), vis=float(s)
                )
                for u, v, s in rows[i, 5:].reshape(17, 3)
            ],
        )
        for i in np.asarray(ids).flatten()
    ]
