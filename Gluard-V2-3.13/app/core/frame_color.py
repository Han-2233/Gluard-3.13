"""帧通道序转换工具（RGB <-> BGR）。

背景（2026-11-18 性能重构）：
    GPU (NVDEC) 后端把 NV12->RGB 在显卡内做完，解码器直接吐 RGB 原生帧（4K）。
    旧代码在采集层对整张 4K 帧做一次 cvtColor(RGB2BGR)（实测 ~4ms/帧、占进程 CPU ~14%），
    但下游真正需要 BGR 的地方都只处理"小块"：
      - 实时层：frame_queue 存的是 resize 后的 640x480，YOLO/画框/推流都吃这份 BGR；
      - 身份层：从 4K 原生帧裁出的头肩 crop，送 InsightFace / 存人脸图。

    通道交换(RGB<->BGR)与空间操作(resize/crop)可交换：
        swap(resize(x)) == resize(swap(x))   # cv2.resize 逐通道独立插值
        swap(crop(x))   == crop(swap(x))     # crop 是纯切片
    因此把转换从"4K 全帧"推迟到"640 帧 / crop 小块"，喂给模型的像素数组逐字节不变，
    精度零影响，却省掉每帧整张 4K 的 cvtColor。

约定（全项目统一，见各调用点注释）：
    - VideoIngest.native_queue : RGB 原生分辨率帧（身份层用，crop 后再转 BGR）
    - VideoIngest.frame_queue  : BGR 缩放帧（实时层/推流用）
    - GpuDecoder.read()        : RGB 原生帧
    - cv2.VideoCapture 后端    : 读到 BGR，由 VideoIngest 统一转 RGB 原生后再分流

实现用 cv2.cvtColor 而非 `frame[:, :, ::-1]`，与原代码完全同一实现，保证逐字节一致。
"""

import cv2


def rgb_to_bgr(frame):
    """RGB uint8 (H,W,3) -> BGR。返回新数组，语义与原 cvtColor(RGB2BGR) 完全一致。"""
    return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)


def bgr_to_rgb(frame):
    """BGR uint8 (H,W,3) -> RGB。CPU 后端读到的 BGR 原生帧归一化为 RGB 用。"""
    return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
