#!/bin/bash
# ============================================================================
# AI 运动监测系统 v2 —— 依赖安装脚本（加速版）
# 通过工作区 pip.conf 走「中科大(USTC) 主源 + 清华(TUNA) 备源」，
# 仅本项目生效，不改动全局 ~/.config/pip/pip.conf。
#
# 与 start.sh 的关系：start.sh 首次创建 face 环境时也会调用同一份 pip.conf；
# 本脚本用于「手动重装 / 换源后刷新 / 单独装依赖」等场景，可重复执行。
#
# 用法：  bash install_deps.sh
# ============================================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$SCRIPT_DIR/app"
ENV_NAME="face"

# --- 关键：让 pip 使用工作区镜像配置（覆盖慢速的全局阿里云源）---
export PIP_CONFIG_FILE="$SCRIPT_DIR/pip.conf"

# --- 定位 conda ---
if [ -f "$HOME/miniconda3/etc/profile.d/conda.sh" ]; then
    source "$HOME/miniconda3/etc/profile.d/conda.sh"
elif command -v conda &>/dev/null; then
    source "$(conda info --base)/etc/profile.d/conda.sh"
else
    echo "[!] 未找到 conda，请先安装 miniconda" >&2
    exit 1
fi
deactivate 2>/dev/null || true

# --- 解析 face 环境绝对路径 ---
ENV_DIR="$(conda env list | awk -v n="$ENV_NAME" '$1==n {print $NF; exit}')"
[ -z "$ENV_DIR" ] && ENV_DIR="$(conda info --base)/envs/$ENV_NAME"
PY="$ENV_DIR/bin/python"
PIP="$ENV_DIR/bin/pip"

echo "=== 使用镜像配置: $PIP_CONFIG_FILE ==="
echo "=== 目标 conda 环境: $ENV_NAME ($ENV_DIR) ==="

# --- 环境不存在则创建 (Python 3.10) ---
if ! conda env list | grep -qE "^${ENV_NAME}[[:space:]]"; then
    echo "[1/4] 创建 conda 环境 ${ENV_NAME} (Python 3.10)..."
    conda create -n "$ENV_NAME" python=3.10 -y
else
    echo "[1/4] conda 环境 ${ENV_NAME} 已存在，复用"
fi

echo "[2/4] 升级 pip..."
"$PIP" install --upgrade pip -q

echo "[3/4] 安装依赖 (requirements.txt)..."
"$PIP" install -r "$APP_DIR/requirements.txt"

# 修正 onnxruntime：insightface 会带入 CPU 版，与 onnxruntime-gpu 冲突
echo "[4/4] 修正 onnxruntime-gpu..."
"$PIP" uninstall -y onnxruntime onnxruntime-gpu || true
"$PIP" install --no-deps onnxruntime-gpu==1.23.2

echo ""
echo "=== 当前生效的 pip 索引源 ==="
"$PIP" config get global.index-url
echo ""
echo "依赖安装完成。运行  bash start.sh  启动服务。"
