#!/bin/bash
# 开发/测试用启动器：设置 conda face 环境 + cuDNN LD_LIBRARY_PATH 后拉起 uvicorn。
# 生产/日常用 start.sh（含依赖安装与模型检查）。本脚本仅用于快速起服务验证。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$SCRIPT_DIR/app"
ENV_DIR="$HOME/miniconda3/envs/face"
PY="$ENV_DIR/bin/python"

SP=$("$PY" -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
for d in "$SP"/nvidia/*/lib; do
    [ -d "$d" ] && export LD_LIBRARY_PATH="$d:${LD_LIBRARY_PATH:-}"
done
export ORT_LOG_SEVERITY_LEVEL=3

cd "$APP_DIR"
exec "$PY" -m uvicorn main:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 3
