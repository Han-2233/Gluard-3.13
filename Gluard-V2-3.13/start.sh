#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$SCRIPT_DIR/app"
ENV_NAME="face"
PORT=8000

# 工作区加速镜像源（中科大主源 + 清华备源），仅本项目 pip 生效，不动全局配置
export PIP_CONFIG_FILE="$SCRIPT_DIR/pip.conf"

# InsightFace buffalo_l 模型（GitHub 直连慢，优先走代理镜像）
IF_ROOT="$APP_DIR/models_data/insightface"
IF_MODELS="$IF_ROOT/models"
BUFFALO_URL="https://github.com/deepinsight/insightface/releases/download/model-zoo/buffalo_l.zip"

echo "=== AI 运动监测系统 v2 (多人 · YOLO) 启动脚本 ==="

# --- 定位 conda ---
if [ -f "$HOME/miniconda3/etc/profile.d/conda.sh" ]; then
    source "$HOME/miniconda3/etc/profile.d/conda.sh"
elif command -v conda &>/dev/null; then
    source "$(conda info --base)/etc/profile.d/conda.sh"
else
    echo "[!] 未找到 conda，请先安装 miniconda" >&2
    exit 1
fi

# 若外部 shell 预激活了其它 venv，先退出，避免 PATH 干扰
deactivate 2>/dev/null || true

# --- 解析 face 环境的绝对路径（不依赖 activate 的 PATH 优先级）---
ENV_DIR="$(conda env list | awk -v n="$ENV_NAME" '$1==n {print $NF; exit}')"
[ -z "$ENV_DIR" ] && ENV_DIR="$(conda info --base)/envs/$ENV_NAME"
PY="$ENV_DIR/bin/python"
PIP="$ENV_DIR/bin/pip"

# --- 首次创建环境并安装依赖 ---
if ! conda env list | grep -qE "^${ENV_NAME}[[:space:]]"; then
    echo "[1/4] 创建 conda 环境 ${ENV_NAME} (Python 3.10)..."
    conda create -n "$ENV_NAME" python=3.10 -y
    echo "[2/4] 安装依赖..."
    "$PIP" install --upgrade pip -q
    "$PIP" install -r "$APP_DIR/requirements.txt"
    # 修正 onnxruntime：insightface 会带入 CPU 版，与 onnxruntime-gpu 冲突
    echo "      修正 onnxruntime-gpu..."
    "$PIP" uninstall -y onnxruntime onnxruntime-gpu || true
    "$PIP" install --no-deps onnxruntime-gpu==1.23.2
else
    echo "[1/4] conda 环境 ${ENV_NAME} 已存在: $ENV_DIR"
    echo "[2/4] 跳过依赖安装（如需重装请删除该环境）"
fi

if [ ! -x "$PY" ]; then
    echo "[!] 未找到环境解释器: $PY" >&2
    exit 1
fi

mkdir -p "$APP_DIR/data"

# --- 暴露 pip 安装的 NVIDIA CUDA 12 运行库给 onnxruntime-gpu ---
# onnxruntime CUDA EP 除 cuDNN/cuBLAS 外，还依赖 cuFFT/cuRAND/CUDA-runtime 等，
# 缺任一都会静默回退 CPU。故遍历 site-packages/nvidia/*/lib 全部加入。
SP=$("$PY" -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
for d in "$SP"/nvidia/*/lib; do
    [ -d "$d" ] && export LD_LIBRARY_PATH="$d:${LD_LIBRARY_PATH:-}"
done
export ORT_LOG_SEVERITY_LEVEL=3

MODEL_DIR="$APP_DIR/models_data"
mkdir -p "$MODEL_DIR"

echo "[3/4] 检查 AI 模型文件..."
# --- YOLO-pose ONNX（多人姿态，M2 使用；运行机不装 ultralytics）---
if [ -f "$MODEL_DIR/yolo11n-pose.onnx" ]; then
    echo "  yolo11n-pose.onnx 已存在"
else
    echo "  [i] 缺少 yolo11n-pose.onnx（M2 需要）。请在导出机运行："
    echo "      python app/scripts/export_yolo_pose.py   # 或 ultralytics 导出 ONNX"
    echo "      放置到 $MODEL_DIR/yolo11n-pose.onnx"
fi

# --- InsightFace buffalo_l 识别模型（M4 使用）---
if [ ! -f "$IF_MODELS/buffalo_l/det_10g.onnx" ] || [ ! -f "$IF_MODELS/buffalo_l/w600k_r50.onnx" ]; then
    echo "  下载 buffalo_l 人脸识别模型..."
    mkdir -p "$IF_MODELS"
    DL_OK=0
    for prefix in "https://gh-proxy.com/" "https://ghfast.top/" ""; do
        echo "    尝试源: ${prefix:-github直连}"
        if curl -L --retry 2 --max-time 600 -o "$IF_MODELS/buffalo_l.zip" "${prefix}${BUFFALO_URL}" \
           && unzip -o -q "$IF_MODELS/buffalo_l.zip" -d "$IF_MODELS/buffalo_l"; then
            DL_OK=1; rm -f "$IF_MODELS/buffalo_l.zip"; break
        fi
    done
    [ "$DL_OK" = "1" ] || echo "  [!] buffalo_l 下载失败，首次启动时 InsightFace 会自行重试下载"
else
    echo "  buffalo_l 模型已存在"
fi

# --- 摄像头连通性 ---
echo "[4/4] 检测摄像头连通性 (192.168.1.201:554)..."
if command -v nc &>/dev/null; then
    nc -z -w2 192.168.1.201 554 2>/dev/null && echo "  端口可达" || echo "  [!] 摄像头不可达，请检查 app/.env"
else
    echo "  (跳过端口检测)"
fi

echo ""
echo "  实时监控: http://localhost:${PORT}"
echo "  API文档:  http://localhost:${PORT}/docs"
echo ""

cd "$APP_DIR"
exec "$PY" -m uvicorn main:app --host 0.0.0.0 --port "$PORT" --timeout-graceful-shutdown 3
