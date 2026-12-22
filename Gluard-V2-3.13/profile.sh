#!/usr/bin/env bash
# 采样 WebRTC 服务端 worker 的 CPU 热点（py-spy dump，定点栈）
PYSPY=/home/tlife/miniconda3/envs/face/bin/py-spy
WPID=$(ps -eo pid,%cpu,comm | awk '$2>10 && $3=="python" {print $1; exit}')
echo "worker PID = $WPID (cpu=$(ps -o %cpu= -p $WPID 2>/dev/null))"
if [ -z "$WPID" ]; then echo "NO WORKER FOUND"; exit 1; fi
echo "=== 5x py-spy dump (1.2s apart) ==="
for i in 1 2 3 4 5; do
  echo "----- dump #$i -----"
  $PYSPY dump --pid "$WPID" 2>&1 | head -30
  sleep 1.2
done
