#!/usr/bin/env bash
# 打包部署套件本身（compose / nginx.conf / config 模板 / .env 模板 / 脚本），
# 方便一次性拷到客户机解压使用，避免 scp -r 目录。
#
# 用法（在仓库根目录执行）：
#   bash docker/deploy/zdhlsxbp/pack-deploy.sh [输出目录]
# 默认输出到 /home/renhao/piflow/piflow-dev/packs/
#
# 客户机解压（与其他包一起内部拷贝到工具箱目录）：
#   mkdir -p /data/piflow/zdhlsxbp-deploy
#   tar xzf piflow-deploy-zdhlsxbp-<时间>.tar.gz -C /data/piflow/zdhlsxbp-deploy
set -euo pipefail

OUT_DIR="${1:-/home/renhao/piflow/piflow-dev/packs}"
NAME="piflow-deploy-zdhlsxbp-$(date +%Y%m%d_%H%M).tar.gz"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$OUT_DIR"

# 包内为套件内容本身（解压到目标目录即可），不含外层 zdhlsxbp/ 目录
tar czf "$OUT_DIR/$NAME" -C "$SCRIPT_DIR" .

echo
echo "部署套件：$OUT_DIR/$NAME（$(du -h "$OUT_DIR/$NAME" | cut -f1)）"
echo "客户机执行："
echo "  mkdir -p /data/piflow/zdhlsxbp-deploy && tar xzf $NAME -C /data/piflow/zdhlsxbp-deploy"
