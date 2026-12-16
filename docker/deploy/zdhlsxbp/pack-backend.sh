#!/usr/bin/env bash
# 打包后端代码包（在构建机对应分支的工作副本里执行）。
#
# 用法：
#   bash docker/deploy/zdhlsxbp/pack-backend.sh [输出目录] [标签]
# 默认输出到 /home/renhao/piflow/piflow-dev/packs/，标签为时间戳。
#
# 包内结构 = 仓库根目录内容，可直接 rsync 覆盖到客户机 app/。
# 不包含：config（客户专属）、workspace 运行数据、前端工程、文档、依赖包缓存、git 元数据。
set -euo pipefail

OUT_DIR="${1:-/home/renhao/piflow/piflow-dev/packs}"
TAG="${2:-$(date +%Y%m%d_%H%M)}"
NAME="piflow-app-zdhlsxbp-$TAG.tar.gz"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
cd "$REPO_ROOT"

[ -f server.py ] || { echo "缺少 server.py，确认在仓库根目录" >&2; exit 1; }
mkdir -p "$OUT_DIR"

STAGE="$(mktemp -d)"
TMP_TAR="$(mktemp)"
trap 'rm -rf "$STAGE" "$TMP_TAR"' EXIT

{
  echo "服务      : 自动化编排流水线(zdhlsxbp)"
  echo "分支      : $(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
  echo "commit    : $(git rev-parse HEAD 2>/dev/null || echo unknown)"
  echo "commit说明: $(git log -1 --pretty=%s 2>/dev/null || echo unknown)"
  echo "打包时间  : $(date '+%Y-%m-%d %H:%M:%S %z')"
  echo "打包主机  : $(hostname)"
  echo "工作区改动:"
  git status --porcelain 2>/dev/null | head -50 || true
} > "$STAGE/DEPLOY_INFO.txt"

# 先生成未压缩 tar，再 gzip，避免依赖 GNU tar 的 --transform
tar cf "$TMP_TAR" \
  -C "$STAGE" DEPLOY_INFO.txt \
  -C "$REPO_ROOT" \
  --exclude='./.git' \
  --exclude='./.idea' \
  --exclude='./.vscode' \
  --exclude='./.venv' \
  --exclude='./.pytest_cache' \
  --exclude='./docs' \
  --exclude='./vue-web' \
  --exclude='./scientific_agents/models' \
  --exclude='./workspace/temp' \
  --exclude='./workspace/users' \
  --exclude='./workspace/outputs' \
  --exclude='./workspace/artifacts' \
  --exclude='./workspace/conversation_history' \
  --exclude='./workspace/logs' \
  --exclude='./logs' \
  --exclude='./config' \
  --exclude='./docker/config' \
  --exclude='./docker/deploy' \
  --exclude='./docker/postgres-data*' \
  --exclude='./docker/run.log' \
  --exclude='./storage/run.log' \
  --exclude='./test' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.log' \
  .
gzip -c "$TMP_TAR" > "$OUT_DIR/$NAME"

echo
echo "代码包：$OUT_DIR/$NAME（$(du -h "$OUT_DIR/$NAME" | cut -f1)）"
echo "包含 commit：$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
echo
echo "把压缩包拷到客户机后执行："
echo "  bash update-backend.sh <代码包.tar.gz> [部署目录，默认 /data/piflow/zdhlsxbp]"
