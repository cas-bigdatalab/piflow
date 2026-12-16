#!/usr/bin/env bash
# 客户机更新后端代码：覆盖 app/ + 同步算子静态资源 + 重启容器。
# 不会动 config/、workspace 用户数据、storage、logs、数据库。
#
# 用法：
#   bash update-backend.sh <代码包.tar.gz> [部署目录]
# 默认部署目录 /data/piflow/znbpzs
set -euo pipefail

PKG="${1:?用法: update-backend.sh <代码包.tar.gz> [部署目录]}"
DEPLOY_DIR="${2:-/data/piflow/znbpzs}"

[ -f "$PKG" ] || { echo "找不到代码包：$PKG" >&2; exit 1; }
[ -d "$DEPLOY_DIR/app" ] || { echo "部署目录不完整：$DEPLOY_DIR/app 不存在，先执行 bootstrap.sh" >&2; exit 1; }
command -v rsync >/dev/null || { echo "缺少 rsync，请先安装：apt-get install -y rsync" >&2; exit 1; }

cd "$DEPLOY_DIR"

# 1) 备份当前代码（不含运行数据）
mkdir -p backup
BK="backup/app-$(date +%F-%H%M).tar.gz"
tar czf "$BK" \
  --exclude='app/workspace' --exclude='app/storage' --exclude='app/logs' \
  app
echo "已备份：$DEPLOY_DIR/$BK"

# 2) 解包并校验
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
tar xzf "$PKG" -C "$TMP"
if [ ! -f "$TMP/server.py" ]; then
  echo "代码包结构异常：缺少 server.py（应为仓库根目录内容）" >&2
  exit 1
fi
if [ -f "$TMP/DEPLOY_INFO.txt" ]; then
  sed -n '1,10p' "$TMP/DEPLOY_INFO.txt"
fi

# 3) 同步代码（保留客户配置与运行数据）
rsync -a --delete \
  --exclude 'workspace/' \
  --exclude 'storage/' \
  --exclude 'logs/' \
  --exclude 'config/' \
  "$TMP/" "$DEPLOY_DIR/app/"
echo "代码已覆盖：$DEPLOY_DIR/app"

# 4) 同步算子静态资源（这些在 workspace 数据目录里，必须单独覆盖）
for d in skills online dag_system_node menu; do
  if [ -d "$TMP/workspace/$d" ]; then
    mkdir -p "$DEPLOY_DIR/workspace/$d"
    rsync -a "$TMP/workspace/$d/" "$DEPLOY_DIR/workspace/$d/"
    echo "已同步 workspace/$d"
  fi
done

# 5) 重启并输出日志
docker compose restart app
sleep 3
docker compose logs --tail 40 app
