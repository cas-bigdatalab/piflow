#!/usr/bin/env bash
# 汇总离线交付包：部署套件 + 后端代码包 + 前端包 + 安装说明，打成一个 tar.gz，
# 供内部拷贝到客户机（客户机与构建机之间无法直连，不依赖 scp / 外网）。
#
# 用法（在仓库根目录执行）：
#   bash docker/deploy/znbpzs/pack-release.sh [产物目录] [标签]
# 默认从 /home/renhao/piflow/piflow-dev/packs 取最新的
#   piflow-app-znbpzs-*.tar.gz 与 piflow-dist-*.tar.gz
set -euo pipefail

PACKS_DIR="${1:-/home/renhao/piflow/piflow-dev/packs}"
TAG="${2:-$(date +%Y%m%d)}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

APP_PKG="$(ls -t "$PACKS_DIR"/piflow-app-znbpzs-*.tar.gz 2>/dev/null | head -1 || true)"
DIST_PKG="$(ls -t "$PACKS_DIR"/piflow-dist-*.tar.gz 2>/dev/null | head -1 || true)"
[ -n "$APP_PKG" ]  || { echo "未找到后端代码包（piflow-app-znbpzs-*.tar.gz），先执行 pack-backend.sh" >&2; exit 1; }
[ -n "$DIST_PKG" ] || { echo "未找到前端包（piflow-dist-*.tar.gz），先执行 pack-frontend.sh 或直接放入 packs 目录" >&2; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
REL="$STAGE/piflow-release-znbpzs-$TAG"
mkdir -p "$REL/deploy" "$REL/packs"

cp -a "$SCRIPT_DIR/." "$REL/deploy/"
cp -a "$APP_PKG" "$DIST_PKG" "$REL/packs/"

cat > "$REL/安装说明.txt" <<'EOT'
智能编排助手（znbpzs）离线交付包

目录：
  deploy/   部署套件（bootstrap / update-* / compose / nginx.conf / config 模板）
  packs/    后端代码包（piflow-app-*.tar.gz）、前端包（piflow-dist-*.tar.gz）

前提：运行时镜像已推送到阿里云仓库，客户机可 pull：
  registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:<tag>
  registry.cn-hangzhou.aliyuncs.com/cnic-piflow/postgres:15
若客户机无法访问仓库，另用 docker save / docker load 离线导入。

步骤（在本目录下执行，DEPLOY 为运行目录）：
  1) bash deploy/bootstrap.sh /data/piflow/znbpzs
  2) 修改 /data/piflow/znbpzs/.env（APP_IMAGE、DEEPSEEK_API_KEY）
     修改 /data/piflow/znbpzs/config/*.yaml（database host 必须是 postgres）
  3) bash deploy/update-backend.sh  packs/piflow-app-*.tar.gz  /data/piflow/znbpzs
     bash deploy/update-frontend.sh packs/piflow-dist-*.tar.gz /data/piflow/znbpzs
  4) cd /data/piflow/znbpzs && docker compose up -d
  5) 验证：
     curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:5179/
     docker compose logs --tail 50 app

旧环境迁移：先停旧容器，搬 workspace / storage / postgres-data / config，
详见 deploy/README.md 的迁移章节（postgres-data 需 sudo 且保留 999:999 属主）。
EOT

tar czf "$PACKS_DIR/piflow-release-znbpzs-$TAG.tar.gz" -C "$STAGE" "piflow-release-znbpzs-$TAG"

echo
echo "交付包：$PACKS_DIR/piflow-release-znbpzs-$TAG.tar.gz"
echo "  后端包：$(basename "$APP_PKG")"
echo "  前端包：$(basename "$DIST_PKG")"
echo "  大小  ：$(du -h "$PACKS_DIR/piflow-release-znbpzs-$TAG.tar.gz" | cut -f1)"
echo
echo "客户机解压：tar xzf piflow-release-znbpzs-$TAG.tar.gz -C /data/transfer"
