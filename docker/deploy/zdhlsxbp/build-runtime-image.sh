#!/usr/bin/env bash
# 构建并推送「自动化编排流水线」运行时镜像（不含业务代码、不含前端产物）。
# 两套服务可共用同一个镜像，只有 requirements.txt 变化时才需要重建。
#
# 用法（在仓库根目录执行）：
#   bash docker/deploy/zdhlsxbp/build-runtime-image.sh [tag]
# 可选环境变量：
#   REGISTRY  默认 registry.cn-hangzhou.aliyuncs.com/cnic-piflow
#   IMAGE     默认 piflow-run
set -euo pipefail

TAG="${1:-$(date +%Y%m%d)}"
REGISTRY="${REGISTRY:-registry.cn-hangzhou.aliyuncs.com/cnic-piflow}"
IMAGE="${IMAGE:-piflow-run}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
cd "$REPO_ROOT"

[ -f requirements.txt ] || { echo "缺少 requirements.txt，确认在仓库根目录" >&2; exit 1; }

echo "构建上下文：$REPO_ROOT"
echo "镜像：$REGISTRY/$IMAGE:$TAG"

docker build -f docker/deploy/zdhlsxbp/Dockerfile.runtime -t "$IMAGE:$TAG" .
docker tag "$IMAGE:$TAG" "$REGISTRY/$IMAGE:$TAG"
docker push "$REGISTRY/$IMAGE:$TAG"

echo
echo "完成。客户机切换镜像："
echo "  cd /data/piflow/zdhlsxbp"
echo "  sed -i 's#^APP_IMAGE=.*#APP_IMAGE=$REGISTRY/$IMAGE:$TAG#' .env"
echo "  docker compose pull app && docker compose up -d app"
