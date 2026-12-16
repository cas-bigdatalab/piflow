#!/usr/bin/env bash
# 客户机首次部署：创建目录、复制模板配置、生成 .env。
# 可重复执行，已存在的配置不会被覆盖。
#
# 用法（把本目录整体拷到客户机后执行）：
#   bash bootstrap.sh [部署目录]
# 默认部署目录 /data/piflow/zdhlsxbp
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="${1:-/data/piflow/zdhlsxbp}"

echo "部署目录：$DEPLOY_DIR"
mkdir -p "$DEPLOY_DIR"/{app,dist,workspace,storage,logs,postgres-data,backup}

# 配置模板 -> config：逐个文件补齐，已存在的保持不动
# （旧环境迁移时 config 目录已存在但可能缺 mcp_servers.yaml / mineru.yaml 等新文件）
mkdir -p "$DEPLOY_DIR/config"
for f in "$SCRIPT_DIR"/config.example/*; do
  base="$(basename "$f")"
  if [ ! -f "$DEPLOY_DIR/config/$base" ]; then
    cp -a "$f" "$DEPLOY_DIR/config/$base"
    echo "已补 config/$base"
  else
    echo "config/$base 已存在，跳过"
  fi
done

# .env
if [ ! -f "$DEPLOY_DIR/.env" ]; then
  cp -a "$SCRIPT_DIR/.env.example" "$DEPLOY_DIR/.env"
  chmod 600 "$DEPLOY_DIR/.env"
  echo "已生成 .env（请填写 APP_IMAGE 与对应的大模型 Key）"
else
  echo ".env 已存在，跳过"
fi

# compose / nginx
for f in docker-compose.yml nginx.conf; do
  if [ ! -f "$DEPLOY_DIR/$f" ]; then
    cp -a "$SCRIPT_DIR/$f" "$DEPLOY_DIR/$f"
    echo "已复制 $f"
  fi
done

cat <<EOF

目录就绪。接下来：
  1) 修改 $DEPLOY_DIR/.env（APP_IMAGE、DEEPSEEK_API_KEY 等）
  2) 修改 $DEPLOY_DIR/config/*.yaml（数据库/大模型/对接系统地址）
  3) 放入后端代码包：bash update-backend.sh <代码包.tar.gz> $DEPLOY_DIR
  4) 放入前端：bash update-frontend.sh <dist包.tar.gz> $DEPLOY_DIR
  5) 启动：cd $DEPLOY_DIR && docker compose up -d
  6) 验证：curl -s -o /dev/null -w '%{http_code}\\n' http://127.0.0.1:\${APP_PORT:-5177}/

直接覆盖已有环境（保留数据）时，先停旧容器，把旧 postgres-data / workspace / storage / config
原文移动到 $DEPLOY_DIR 对应目录，再执行第 3 步起。
EOF
