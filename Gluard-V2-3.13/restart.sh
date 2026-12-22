#!/bin/bash
cd /home/tlife/projects/videoServer/v2/app
PY=/home/tlife/miniconda3/envs/face/bin/python
SP=$($PY -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
for d in $SP/nvidia/*/lib; do [ -d "$d" ] && export LD_LIBRARY_PATH="$d:${LD_LIBRARY_PATH:-}"; done
export ORT_LOG_SEVERITY_LEVEL=3
pkill -f "uvicorn main:app"; sleep 2; pkill -9 -f "multiprocessing.spawn" 2>/dev/null; sleep 1
nohup $PY -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload --timeout-graceful-shutdown 3 >> /home/tlife/projects/videoServer/v2/server.log 2>&1 < /dev/null &
disown
sleep 2
echo "RESTART_DONE pid=$(pgrep -f 'uvicorn main:app' | head -1)"
