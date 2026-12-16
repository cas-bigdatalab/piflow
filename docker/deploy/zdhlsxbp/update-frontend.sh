#!/usr/bin/env bash
# 客户机更新前端：清空 dist 内容并覆盖新产物，不需要重启容器。
#
# 用法：
#   bash update-frontend.sh <dist包.tar.gz|dist.zip> [部署目录]
# 默认部署目录 /data/piflow/zdhlsxbp
#
# 注意：不要 rm -rf dist 目录本身（bind mount 源，删除重建会导致 nginx 403），
#       本脚本只清空目录内容。
set -euo pipefail

PKG="${1:?用法: update-frontend.sh <dist包.tar.gz|dist.zip> [部署目录]}"
DEPLOY_DIR="${2:-/data/piflow/zdhlsxbp}"

[ -f "$PKG" ] || { echo "找不到前端包：$PKG" >&2; exit 1; }
[ -d "$DEPLOY_DIR" ] || { echo "部署目录不存在：$DEPLOY_DIR（先执行 bootstrap.sh）" >&2; exit 1; }

cd "$DEPLOY_DIR"
mkdir -p dist backup

# 1) 备份当前前端
mkdir -p backup
BK="backup/dist-$(date +%F-%H%M).tar.gz"
tar czf "$BK" -C dist .
echo "已备份：$DEPLOY_DIR/$BK"

# 2) 解包（兼容 dist.tar.gz 与 dist.zip 两种产物）
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
case "$PKG" in
  *.zip) unzip -q "$PKG" -d "$TMP" ;;
  *)     tar xzf "$PKG" -C "$TMP" ;;
esac

SRC="$TMP"
if [ -f "$TMP/dist/index.html" ]; then
  SRC="$TMP/dist"          # zip 包外层多一层 dist/
fi
[ -f "$SRC/index.html" ] || { echo "包结构异常：未找到 index.html" >&2; exit 1; }

# 3) 清空内容（保留目录本身）后覆盖
find dist -mindepth 1 -delete
cp -a "$SRC/." dist/
rm -f dist/BUILD_INFO.txt

# 4) 自检
if grep -rq '/api/piflow/v1' dist/assets 2>/dev/null; then
  echo "接口前缀检查：通过"
else
  echo "警告：dist/assets 中未找到 /api/piflow/v1，确认前端使用 build:prod 构建" >&2
fi
ABS="$(grep -rhoE 'https?://[0-9]{1,3}(\.[0-9]{1,3}){3}(:[0-9]+)?' dist 2>/dev/null | sort -u || true)"
if [ -n "$ABS" ]; then
  echo "警告：产物中存在绝对 IP 地址，客户环境可能不可达：" >&2
  echo "$ABS" >&2
fi

PORT="$(grep -E '^APP_PORT=' .env 2>/dev/null | cut -d= -f2 || true)"
PORT="${PORT:-5177}"
echo
echo "前端已更新。浏览器需强制刷新（Ctrl+Shift+R）。"
echo "自检：curl -s -o /dev/null -w '%{http_code}\\n' http://127.0.0.1:$PORT/"
