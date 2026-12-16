#!/usr/bin/env bash
# 整理并打包前端 dist 目录（构建机上执行，也可在客户机执行）。
#
# 用法：
#   bash pack-frontend.sh <dist目录> [输出目录]
# 输出目录默认 /home/renhao/piflow/piflow-dev/packs
#
# 处理内容：
#   - 删除 BUILD_INFO.txt（避免被公网直接下载，泄露分支/构建人信息）
#   - 删除 *.map 与 .env*（防止源码与密钥泄漏）
#   - 校验：index.html 存在、assets 内不出现 http://ip:port 绝对地址
# 输出：piflow-dist-znbpzs-<时间>.tar.gz（解压即 dist 根目录）
set -euo pipefail

SRC="${1:?用法: pack-frontend.sh <dist目录> [输出目录]}"
OUT_DIR="${2:-/home/renhao/piflow/piflow-dev/packs}"
NAME="piflow-dist-znbpzs-$(date +%Y%m%d_%H%M).tar.gz"

[ -f "$SRC/index.html" ] || { echo "目录内没有 index.html：$SRC" >&2; exit 1; }
mkdir -p "$OUT_DIR"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cp -a "$SRC/." "$TMP/"

rm -f "$TMP/BUILD_INFO.txt"
find "$TMP" -name '*.map' -delete
find "$TMP" -name '.env*' -delete

if ! grep -rq '/api/piflow/v1' "$TMP/assets" 2>/dev/null; then
  echo "警告：assets 中未找到 /api/piflow/v1，确认构建使用了 .env.production（build:prod）" >&2
fi

ABS="$(grep -rhoE 'https?://[0-9]{1,3}(\.[0-9]{1,3}){3}(:[0-9]+)?' "$TMP" 2>/dev/null | sort -u || true)"
if [ -n "$ABS" ]; then
  echo "警告：产物中存在绝对 IP 地址，客户环境可能不可达：" >&2
  echo "$ABS" >&2
fi

tar czf "$OUT_DIR/$NAME" -C "$TMP" .

echo
echo "前端包：$OUT_DIR/$NAME（$(du -h "$OUT_DIR/$NAME" | cut -f1)）"
du -sh "$TMP"/downloadFile 2>/dev/null || true
