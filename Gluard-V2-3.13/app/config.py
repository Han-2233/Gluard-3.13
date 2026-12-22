import os
from pydantic_settings import BaseSettings
from typing import Optional, List

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Settings(BaseSettings):
    # ---- 摄像头 / 视频 ----
    RTSP_URL: str = ""
    RTSP_USERNAME: Optional[str] = ""
    RTSP_PASSWORD: Optional[str] = ""
    FRAME_WIDTH: int = 1920
    FRAME_HEIGHT: int = 1080
    FPS_TARGET: int = 15
    # RTSP 采集解码后端："cpu"=cv2 软解（默认，行为不变）；"gpu"=NVDEC 硬解
    # （需 PyNvVideoCodec + av，见 core/gpu_decoder.py；GPU 不可用时自动降级 cpu）
    CAPTURE_DECODE_BACKEND: str = "gpu"

    # ---- 服务 ----
    SERVER_HOST: str = "0.0.0.0"
    SERVER_PORT: int = 8000
    DB_PATH: str = "./data/exercise_v2.db"

    # ---- 对外对接（服务器B 人脸认领）----
    # 对外接口 /api/external/* 的鉴权密钥；为空则对外接口一律 503（默认未启用，fail-closed）
    EXTERNAL_API_KEY: str = ""
    # ---- 云端 gluard 用户清单接口（人脸认领对接）----
    GLUARD_API_BASE: str = ""

    # ---- 模型目录 ----
    MODEL_DIR: str = os.path.join(_BASE_DIR, "models_data")

    # ---- YOLO-pose（多人：检测框 + 17 COCO 关键点，走 GPU）----
    YOLO_POSE_MODEL: str = os.path.join(_BASE_DIR, "models_data", "yolo11m-pose-960x544.onnx")
    YOLO_IMG_SIZE: int = 960
    YOLO_CONF_THRESHOLD: float = 0.40
    YOLO_IOU_THRESHOLD: float = 0.45
    YOLO_MAX_PERSONS: int = 8

    # ---- onnxruntime GPU providers（YOLO 与 InsightFace 共用）----
    ORT_PROVIDERS: List[str] = ["CUDAExecutionProvider", "CPUExecutionProvider"]

    # ---- InsightFace 人脸识别（异步低频）----
    FACE_MODEL_ROOT: str = os.path.join(_BASE_DIR, "models_data", "insightface")
    FACE_MODEL_NAME: str = "buffalo_l"
    FACE_DET_THRESHOLD: float = 0.5
    FACE_MATCH_THRESHOLD: float = 0.40
    FACE_MAX_NUM: int = 8
    FACE_DET_SIZE: int = 640                   # 每张“头肩裁剪图”送进 SCRFD 的检测尺寸(长边)
    FACE_INTERVAL_SEC: float = 0.7          # 异步身份层识别频率（秒）
    FACE_MIN_BBOX: int = 40                  # 人脸框小于此【原生帧】像素不识别（质量门控）
    FACE_CROP_HEAD_RATIO: float = 0.55       # 按人裁剪：取人体框上部该比例作头肩区
    FACE_CROP_PAD: float = 0.15              # 按人裁剪：四周外扩比例(容忍检测框偏差)
    # 陌生人聚类/归并阈值：比正式识别(FACE_MATCH_THRESHOLD)更宽，
    # 让同一人跨角度/光线优先并入已有 guest、并在注册时扫齐同源，减少"一人多张脸"。
    GUEST_CLUSTER_THRESHOLD: float = 0.30

    # ---- 多目标跟踪 ----
    TRACK_IOU_THRESHOLD: float = 0.20
    TRACK_MAX_AGE: int = 15                  # 连续多少帧未匹配则删除 track
    TRACK_CENTROID_THRESHOLD: float = 0.45   # 关键点质心邻近度兜底关联阈值（IoU 失效时，如俯身姿态框剧变）

    # ---- 运动分析 / 卡路里 ----
    MOTION_WINDOW_SIZE: int = 30
    MOTION_CONF_THRESHOLD: float = 0.5       # 低于此置信度降级为 other
    WEIGHT_DEFAULT_KG: float = 70.0
    HEIGHT_DEFAULT_CM: float = 170.0

    # ---- 轨迹淡出 ----
    TRAJECTORY_MAX_POINTS: int = 50
    TRAJECTORY_POINT_TTL: float = 2.0
    TRAJECTORY_SAMPLE_SEC: float = 2.0     # 位置轨迹入库采样间隔（每人每 N 秒一个点）

    class Config:
        env_file = os.path.join(_BASE_DIR, ".env")


settings = Settings()
