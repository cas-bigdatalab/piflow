#!/usr/bin/env bash
# 客户机更新后端代码：覆盖 app/ + 同步算子静态资源 + 重启容器。
# 不会动 config/、workspace 用户数据、storage、logs、数据库。
#
# 用法：
#   bash update-backend.sh <代码包.tar.gz> [部署目录]
# 默认部署目录 /data/piflow/zdhlsxbp
set -euo pipefail

PKG="${1:?用法: update-backend.sh <代码包.tar.gz> [部署目录]}"
DEPLOY_DIR="${2:-/data/piflow/zdhlsxbp}"

[ -f "$PKG" ] || { echo "找不到代码包：$PKG" >&2; exit 1; }
[ -d "$DEPLOY_DIR" ] || { echo "部署目录不存在：$DEPLOY_DIR（先执行 bootstrap.sh）" >&2; exit 1; }
command -v rsync >/dev/null || { echo "缺少 rsync，请先安装：apt-get install -y rsync" >&2; exit 1; }

cd "$DEPLOY_DIR"

# 首次部署时目录可能还没建，直接补齐
mkdir -p app backup

# 1) 备份当前代码（不含运行数据）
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

# 4) 同步算子与系统节点：以发布包为准做镜像式覆盖（新版删除的算子也会被移除）
#    该服务未开放算子生成功能，客户现场不存在自建算子，因此可以安全使用 --delete。
#    若以后开放算子生成，去掉 --delete 改为增量覆盖。
#    注意：workspace 下仅同步以下 4 个目录，temp/users/outputs/artifacts/
#    conversation_history/dataset 等运行数据完全不触碰。
[ -d "$TMP/workspace/skills" ] || { echo "代码包缺少 workspace/skills，终止同步" >&2; exit 1; }
SKILL_COUNT="$(find "$TMP/workspace/skills" -mindepth 1 -maxdepth 1 -type d | wc -l | tr -d ' ')"
[ "$SKILL_COUNT" -ge 1 ] || { echo "代码包 workspace/skills 为空，终止同步" >&2; exit 1; }
echo "包内算子目录：$SKILL_COUNT 个"

for d in skills online dag_system_node menu; do
  if [ -d "$TMP/workspace/$d" ]; then
    mkdir -p "$DEPLOY_DIR/workspace/$d"
    rsync -a --delete "$TMP/workspace/$d/" "$DEPLOY_DIR/workspace/$d/"
    echo "已镜像同步 workspace/$d（$(find "$DEPLOY_DIR/workspace/$d" -mindepth 1 -maxdepth 1 | wc -l) 项）"
  fi
done

# 5) 重启（首次部署时容器还不存在，提示用 up -d）
if [ -n "$(docker compose ps -q app 2>/dev/null)" ]; then
  docker compose restart app
  sleep 3
  docker compose logs --tail 40 app
else
  echo "代码已就位，容器尚未创建，首次启动请执行："
  echo "  cd $DEPLOY_DIR && docker compose up -d"
fi
