import logging
from typing import Dict, List, Optional

import numpy as np

from core.frame_color import rgb_to_bgr

logger = logging.getLogger(__name__)

try:
    from insightface.app import FaceAnalysis
    _IF_OK = True
except Exception as _e:  # pragma: no cover - 环境依赖
    FaceAnalysis = None
    _IF_OK = False
    _IF_ERR = _e


def emb_to_bytes(emb: np.ndarray) -> bytes:
    return np.asarray(emb, dtype=np.float32).tobytes()


def bytes_to_emb(raw) -> Optional[np.ndarray]:
    if raw is None:
        return None
    arr = np.frombuffer(raw, dtype=np.float32)
    return arr if arr.size else None


def cosine_sim(a, b) -> float:
    """两个 embedding（bytes 或 np）的归一化余弦相似度，无效返回 -1。"""
    if isinstance(a, (bytes, bytearray)):
        a = bytes_to_emb(a)
    if isinstance(b, (bytes, bytearray)):
        b = bytes_to_emb(b)
    if a is None or b is None or getattr(a, "size", 0) == 0 or getattr(b, "size", 0) == 0:
        return -1.0
    a = np.asarray(a, dtype=np.float32); b = np.asarray(b, dtype=np.float32)
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na <= 0 or nb <= 0:
        return -1.0
    return float(np.dot(a / na, b / nb))


class FaceRecognizer:
    """InsightFace 人脸识别（异步低频层用）。

    - SCRFD 检测 + ArcFace 512 维 embedding，走 onnxruntime-gpu（与 YOLO 共用 CUDA）。
    - 维护已注册人脸（user_id -> embedding），归一化余弦匹配。
    - 模型/依赖缺失时优雅降级：detect 返回空，绝不拖垮实时层。
    """

    def __init__(self, model_name: str, model_root: str, providers: Optional[List[str]] = None,
                 det_threshold: float = 0.5, match_threshold: float = 0.40,
                 max_num: int = 8, det_size: int = 640, min_bbox: int = 40,
                 crop_head_ratio: float = 0.55, crop_pad: float = 0.15):
        self.match_threshold = match_threshold
        self.max_num = max_num
        self.det_size = det_size
        self.min_bbox = min_bbox
        self.crop_head_ratio = crop_head_ratio   # 头肩区占人体框上部比例
        self.crop_pad = crop_pad                  # 裁剪四周外扩比例
        self.available = False
        self.app = None
        self._registered: Dict[int, np.ndarray] = {}

        if not _IF_OK:
            logger.warning(f"InsightFace 不可用，身份层降级关闭: {_IF_ERR}")
            return
        try:
            self.app = FaceAnalysis(
                name=model_name, root=model_root,
                providers=providers or ["CUDAExecutionProvider", "CPUExecutionProvider"],
                allowed_modules=["detection", "recognition"],
            )
            try:
                self.app.prepare(ctx_id=0, det_size=(det_size, det_size))
            except Exception as e:
                logger.warning(f"人脸 GPU 初始化失败，回落 CPU: {e}")
                self.app.prepare(ctx_id=-1, det_size=(det_size, det_size))
            self.available = True
            logger.info(f"FaceRecognizer 就绪: {model_name}")
        except Exception as e:
            logger.warning(f"FaceRecognizer 初始化失败，身份层降级关闭: {e}")
            self.available = False

    def load_registered_faces(self, users: List[Dict]):
        """users: [{id, embedding(bytes 或 np)}]"""
        self._registered.clear()
        for u in users:
            emb = u.get("embedding")
            if emb is None:
                continue
            if isinstance(emb, (bytes, bytearray)):
                emb = bytes_to_emb(emb)
            if emb is not None and getattr(emb, "size", 0) > 0:
                self._registered[u["id"]] = np.asarray(emb, dtype=np.float32)
        logger.info(f"已载入 {len(self._registered)} 个注册人脸")

    def register_face(self, user_id: int, embedding):
        if isinstance(embedding, (bytes, bytearray)):
            embedding = bytes_to_emb(embedding)
        if embedding is not None:
            self._registered[user_id] = np.asarray(embedding, dtype=np.float32)

    def detect(self, frame: np.ndarray, boxes: Optional[List] = None,
               frame_is_rgb: bool = False) -> List[Dict]:
        """返回 [{bbox:[x,y,w,h], embedding(np), det_score}]，含质量门控。

        - boxes 提供人体框时：走"按人裁头肩区再检测"，每张脸独享 det_size 预算，
          远距小脸被放大 -> 识别距离显著提升。bbox 映射回 frame 坐标。
        - boxes 为空：对整帧检测（傅底）。
        - frame_is_rgb: frame 通道序。True=RGB（GPU 原生帧）， crop 后转 BGR 再送模型；
          False=BGR（CPU 帧 / frame_queue），直接用。默认 False 保持旧调用兼容。
        """
        if not self.available or frame is None:
            return []
        if boxes:
            return self._detect_by_crop(frame, boxes, frame_is_rgb)
        return self._detect_full(frame, frame_is_rgb)

    def _detect_by_crop(self, frame: np.ndarray, boxes: List,
                        frame_is_rgb: bool = False) -> List[Dict]:
        H, W = frame.shape[:2]
        out: List[Dict] = []
        for bx in boxes[:self.max_num]:
            x, y, w, h = bx[0], bx[1], bx[2], bx[3]
            if w <= 0 or h <= 0:
                continue
            # 取人体框上部 head 区（脸通常在上半部），四周外扩容错
            pad_x, pad_y = w * self.crop_pad, h * self.crop_pad
            hx0 = int(max(0, x - pad_x))
            hy0 = int(max(0, y - pad_y))
            hx1 = int(min(W, x + w + pad_x))
            hy1 = int(min(H, y + h * self.crop_head_ratio + pad_y))
            if hx1 - hx0 < self.min_bbox or hy1 - hy0 < self.min_bbox:
                continue
            crop = frame[hy0:hy1, hx0:hx1]
            # InsightFace 期望 BGR：GPU 原生帧是 RGB，在小 crop 上转（逐字节等价，精度零影响）
            if frame_is_rgb:
                crop = rgb_to_bgr(crop)
            try:
                cfaces = self.app.get(crop)
            except Exception as e:
                logger.debug(f"裁剪区人脸检测异常: {e}")
                continue
            if not cfaces:
                continue
            best, best_area = None, -1.0
            for f in cfaces:
                fx1, fy1, fx2, fy2 = f.bbox
                area = float((fx2 - fx1) * (fy2 - fy1))
                if area > best_area:
                    best_area, best = area, f
            if best is None:
                continue
            fx1, fy1, fx2, fy2 = best.bbox
            gw, gh = int(fx2 - fx1), int(fy2 - fy1)
            if gw < self.min_bbox or gh < self.min_bbox:
                continue
            emb = getattr(best, "normed_embedding", None)
            if emb is None:
                continue
            out.append({
                "bbox": [int(hx0 + fx1), int(hy0 + fy1), gw, gh],
                "embedding": np.asarray(emb, dtype=np.float32),
                "det_score": float(best.det_score),
            })
        return out

    def _detect_full(self, frame: np.ndarray, frame_is_rgb: bool = False) -> List[Dict]:
        """整帧人脸检测（傅底）：脸不够大直接丢弃。"""
        out = []
        try:
            if frame_is_rgb:
                frame = rgb_to_bgr(frame)
            faces = self.app.get(frame)
        except Exception as e:
            logger.debug(f"人脸检测异常: {e}")
            return []
        for f in faces[:self.max_num]:
            x1, y1, x2, y2 = f.bbox
            w, h = int(x2 - x1), int(y2 - y1)
            if w < self.min_bbox or h < self.min_bbox:
                continue  # 质量门控：脸太小/太远不识别
            emb = getattr(f, "normed_embedding", None)
            if emb is None:
                continue
            out.append({
                "bbox": [int(x1), int(y1), w, h],
                "embedding": np.asarray(emb, dtype=np.float32),
                "det_score": float(f.det_score),
            })
        return out

    def match(self, embedding: np.ndarray) -> Optional[int]:
        """匹配已注册用户，返回 user_id 或 None。"""
        if embedding is None or not self._registered:
            return None
        emb = np.asarray(embedding, dtype=np.float32)
        n = np.linalg.norm(emb)
        if n <= 0:
            return None
        emb = emb / n
        best_id, best_sim = None, -1.0
        for uid, reg in self._registered.items():
            if reg.shape != emb.shape:
                continue
            rn = np.linalg.norm(reg)
            if rn <= 0:
                continue
            sim = float(np.dot(emb, reg / rn))
            if sim > best_sim:
                best_sim, best_id = sim, uid
        return best_id if best_sim >= self.match_threshold else None

    def release(self):
        self.app = None
        self.available = False
