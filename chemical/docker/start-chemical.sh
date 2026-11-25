#!/bin/sh
set -eu

cd /opt/flow-deepagents

# 提前失败，避免 Nginx 已启动但后端导入失败时容器仍保持运行。
python -c 'import server'
nginx -t

# 8081 会单独映射到宿主机 8082，因此必须监听容器网卡地址。
python -m uvicorn server:app --host 0.0.0.0 --port 8081 &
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

trap cleanup INT TERM EXIT

nginx -g 'daemon off;' &
NGINX_PID=$!

while kill -0 "$BACKEND_PID" 2>/dev/null && kill -0 "$NGINX_PID" 2>/dev/null; do
  sleep 1
done

cleanup
wait "$BACKEND_PID" 2>/dev/null || true
wait "$NGINX_PID" 2>/dev/null || true
