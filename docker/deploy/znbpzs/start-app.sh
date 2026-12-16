#!/bin/sh
# 容器入口：同时拉起 uvicorn 与 nginx，任一退出则整体退出。
# 代码目录由宿主机挂载到 /opt/flow-deepagents，镜像内不含业务代码。
set -eu

cd /opt/flow-deepagents

if [ ! -f server.py ]; then
  echo "[start-app] 未找到 /opt/flow-deepagents/server.py，请检查代码目录挂载" >&2
  exit 1
fi

# 提前暴露导入错误，避免 uvicorn 后台启动后静默失败
python -c 'import server'

python -m uvicorn server:app --host 127.0.0.1 --port 8081 &
BACKEND_PID=$!

cleanup() {
  if kill -0 "$BACKEND_PID" 2>/dev/null; then
    kill "$BACKEND_PID" 2>/dev/null || true
    wait "$BACKEND_PID" 2>/dev/null || true
  fi
  if [ -n "${NGINX_PID:-}" ] && kill -0 "$NGINX_PID" 2>/dev/null; then
    kill "$NGINX_PID" 2>/dev/null || true
    wait "$NGINX_PID" 2>/dev/null || true
  fi
}
trap cleanup INT TERM

nginx -g 'daemon off;' &
NGINX_PID=$!

while kill -0 "$BACKEND_PID" 2>/dev/null && kill -0 "$NGINX_PID" 2>/dev/null; do
  sleep 1
done

cleanup
wait "$BACKEND_PID" 2>/dev/null || true
wait "$NGINX_PID" 2>/dev/null || true
