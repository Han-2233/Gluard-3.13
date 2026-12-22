import logging
import time
from .pose_recovery import Recovery
from .native_pose import Detail
import os
from typing import Dict, List, Optional

import cv2
import numpy as np

try:
    import onnxruntime as ort
except Exception as e:  # pragma: no cover
    ort = None
    _ort_error = e

logger = logging.getLogger(__name__)

# ---- COCO 17 keypoints ----
KEYPOINT_NAMES = [
    "nose", "left_eye", "right_eye", "left_ear", "right_ear",
    "left_shoulder", "right_shoulder", "left_elbow", "right_elbow",
    "left_wrist", "right_wrist", "left_hip", "right_hip",
    "left_knee", "right_knee", "left_ankle", "right_ankle",
]

# Skeleton connections (official COCO topology)
SKELETON = [
    (0, 1), (0, 2), (1, 3), (2, 4),          # head
    (0, 5), (0, 6), (5, 6),                   # neck/shoulders
    (5, 7), (7, 9), (6, 8), (8, 10),          # arms
    (5, 11), (6, 12), (11, 12),               # torso
    (11, 13), (13, 15), (12, 14), (14, 16),   # legs
]

N_KEYPOINTS = 17


def _input_shape(shape, limit):
    if len(shape) != 4 or any(isinstance(a, int) and a != b for a,b in zip(shape, (1,3))):
        raise ValueError("expected batch 1, BGR to RGB, NCHW")
    h, w = (v if isinstance(v, int) else limit for v in shape[-2:])
    if min(h,w) < 32 or max(h,w) != limit or h % 32 or w % 32:
        raise ValueError(f"model input {w}x{h} mismatches configured edge {limit}")
    return h, w


class PoseEstimator:
    """YOLO-pose (yolov8n-pose / yolo11n-pose ONNX) multi-person pose estimation.

    Single model outputs both the person detection box and 17 COCO keypoints.
    Keypoints only exist inside a detected person box, which structurally
    eliminates the "furniture hallucination skeleton" problem. Runs on
    onnxruntime-gpu (shares CUDA/cuDNN with InsightFace).
    """

    def __init__(
        self,
        model_path: str,
        img_size: int = 640,
        conf_threshold: float = 0.40,
        iou_threshold: float = 0.45,
        max_persons: int = 8,
        providers: Optional[List[str]] = None,
    ):
        if ort is None:
            raise RuntimeError("onnxruntime unavailable: %s" % _ort_error)
        if not os.path.isfile(model_path):
            raise FileNotFoundError(
                "YOLO-pose ONNX missing: %s (run scripts/export_yolo_pose.py first)" % model_path
            )
        self.model_path = model_path
        self.img_size = img_size
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.max_persons = max_persons

        avail = ort.get_available_providers()
        wanted = providers or ["CUDAExecutionProvider", "CPUExecutionProvider"]
        used = [p for p in wanted if p in avail]
        options = ort.SessionOptions()
        if not used:
            used = ["CPUExecutionProvider"]
        if "DmlExecutionProvider" in used:
            # Windows preview only. The server continues to use CUDA.
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            options.intra_op_num_threads = 2
            adapter = int(os.environ.get("GLUARD_DML_DEVICE", "0"))
            used = [(p, {"device_id": adapter}) if p == "DmlExecutionProvider" else p for p in used]
        if used == ["CPUExecutionProvider"]:
            options.intra_op_num_threads = min(4, os.cpu_count() or 1)
            options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(model_path, sess_options=options, providers=used)
        self.recovery = Recovery()
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.input_hw = _input_shape(inp.shape, img_size)
        self.detail = Detail(self.input_hw[1],self.input_hw[0])
        self.backend = self.session.get_providers()[0]
        self.profile = f"{os.path.basename(model_path).split('-')[0]} {self.input_hw[1]}×{self.input_hw[0]} {self.backend.split('Execution')[0]}"
        if inp.type != "tensor(float)" or len(self.session.get_outputs()[0].shape) != 3:
            raise ValueError("expected FP32 pose model with a 3D output")
        dims = self.session.get_outputs()[0].shape[1:]
        if all(isinstance(v, int) for v in dims) and 56 not in dims:
            raise ValueError("expected 17 COCO joints")
        logger.info("PoseEstimator loaded: %s | providers=%s",
                    os.path.basename(model_path), self.session.get_providers())

    def estimate(self, frame: np.ndarray, *, rgb=False, refine=False) -> List[Dict]:
        """Return persons: [{bbox:[x,y,w,h], conf, keypoints:[{id,x,y,vis,pixel_x,pixel_y}*17]}]."""
        if frame is None:
            return []
        now = time.monotonic()
        detect = (lambda image: self.detect(image, rgb=True)) if rgb else self.detect
        before = self.recovery.retries
        rows = self.recovery.infer(frame, detect, now)
        # Recovery has priority over optional joint refinement.
        if refine and before == self.recovery.retries:
            rows = self.detail.refine(frame, rows, detect, now, time.monotonic()-now)
        return rows

    def detect(self, frame, *, rgb=False):
        h0, w0 = frame.shape[:2]
        blob, gain, (pad_w, pad_h) = self._preprocess(frame, rgb=rgb)
        out = self.session.run(None, {self.input_name: blob})[0]  # typical shape [1, 56, 8400]
        return self._postprocess(out, gain, (pad_w, pad_h), (w0, h0))

    # ---------- preprocess: letterbox ----------
    def _preprocess(self, frame: np.ndarray, *, rgb=False):
        h0, w0 = frame.shape[:2]
        height, width = getattr(self, "input_hw", (self.img_size, self.img_size))
        gain = min(height / h0, width / w0)
        new_w, new_h = int(round(w0 * gain)), int(round(h0 * gain))
        resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        pad_w, pad_h = (width - new_w) // 2, (height - new_h) // 2
        canvas = cv2.copyMakeBorder(resized, pad_h, height-new_h-pad_h, pad_w, width-new_w-pad_w,
                                    cv2.BORDER_CONSTANT, value=(114,114,114))
        blob = cv2.dnn.blobFromImage(canvas, 1/255., swapRB=not rgb)
        return blob, gain, (pad_w, pad_h)

    # ---------- postprocess: decode + NMS ----------
    def _postprocess(self, out, gain, pad, orig_size):
        # normalize to [N, C], C = 4 + 1 + 17*3 = 56
        pred = out[0] if out.ndim == 3 else out
        if pred.shape[0] == 56:
            pred = pred.T  # [56, 8400] -> [8400, 56]

        boxes_raw = pred[:, 0:4]        # cx, cy, w, h (letterbox space)
        scores = pred[:, 4]             # person confidence
        kpts_raw = pred[:, 5:5 + N_KEYPOINTS * 3].reshape(-1, N_KEYPOINTS, 3)

        mask = scores >= self.conf_threshold
        if not np.any(mask):
            return []
        boxes_raw, scores, kpts_raw = boxes_raw[mask], scores[mask], kpts_raw[mask]

        cx, cy, w, h = boxes_raw[:, 0], boxes_raw[:, 1], boxes_raw[:, 2], boxes_raw[:, 3]
        xyxy = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)

        keep = self._nms(xyxy, scores, self.iou_threshold, self.max_persons)
        pad_w, pad_h = pad
        ow, oh = orig_size

        persons = []
        for idx in keep:
            x1, y1, x2, y2 = xyxy[idx]
            # map back to original pixels: subtract pad, divide gain, clip into frame
            x1 = np.clip((x1 - pad_w) / gain, 0, ow - 1)
            y1 = np.clip((y1 - pad_h) / gain, 0, oh - 1)
            x2 = np.clip((x2 - pad_w) / gain, 0, ow - 1)
            y2 = np.clip((y2 - pad_h) / gain, 0, oh - 1)
            bbox = [int(x1), int(y1), int(x2 - x1), int(y2 - y1)]

            keypoints = []
            for k in range(N_KEYPOINTS):
                kx, ky, kvis = kpts_raw[idx, k]
                px = int(np.clip((kx - pad_w) / gain, 0, ow - 1))
                py = int(np.clip((ky - pad_h) / gain, 0, oh - 1))
                keypoints.append({
                    "id": k,
                    "x": float(kx), "y": float(ky),        # letterbox-space coords
                    "vis": float(kvis),                      # keypoint visibility
                    "pixel_x": px, "pixel_y": py,           # original pixel coords
                })

            persons.append({
                "bbox": bbox,
                "conf": float(scores[idx]),
                "keypoints": keypoints,
            })
        return persons

    @staticmethod
    def _nms(xyxy, scores, iou_thr, max_keep):
        x1, y1, x2, y2 = xyxy[:, 0], xyxy[:, 1], xyxy[:, 2], xyxy[:, 3]
        areas = np.maximum(0, x2 - x1) * np.maximum(0, y2 - y1)
        order = scores.argsort()[::-1]
        keep = []
        while order.size > 0 and len(keep) < max_keep:
            i = order[0]
            keep.append(int(i))
            if order.size == 1:
                break
            rest = order[1:]
            xx1 = np.maximum(x1[i], x1[rest])
            yy1 = np.maximum(y1[i], y1[rest])
            xx2 = np.minimum(x2[i], x2[rest])
            yy2 = np.minimum(y2[i], y2[rest])
            inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
            union = areas[i] + areas[rest] - inter + 1e-9
            iou = inter / union
            order = rest[iou <= iou_thr]
        return keep

    def release(self):
        # session reclaimed by GC; kept to align with pipeline.stop
        pass
