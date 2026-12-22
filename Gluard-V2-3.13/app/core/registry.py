"""进程内 pipeline 单例注册表。

避免 WebRTC 路由 `from main import pipeline` 导致的循环导入：
main 在 lifespan 里 set_pipeline(pipeline)，路由模块通过 get_pipeline() 取用。
"""
_pipeline = None


def set_pipeline(p):
    global _pipeline
    _pipeline = p


def get_pipeline():
    return _pipeline
