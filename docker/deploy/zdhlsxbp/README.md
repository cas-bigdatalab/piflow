# 自动化编排流水线（zdhlsxbp）部署与更新

适用形态：**运行时镜像只装依赖，代码 / 前端 / 配置 / 数据全部挂载**。
日常更新只需替换文件 + 重启，不重建镜像、不重新打包前端进镜像。
不含任何化工专业软件（Gaussian / Multiwfn 均不涉及）。

## 1. 文件说明

| 文件 | 作用 | 在哪执行 |
|---|---|---|
| `Dockerfile.runtime` | 运行时镜像（python 依赖 + nginx + 启动脚本，无代码） | 构建机 |
| `build-runtime-image.sh` | 构建并推送镜像 | 构建机 |
| `start-app.sh` | 容器入口（uvicorn + nginx） | 打进镜像 |
| `pack-backend.sh` | 打后端代码包（排除文档/数据/前端工程） | 构建机 |
| `pack-frontend.sh` | 整理并打前端 dist 包（清理 BUILD_INFO/.map/.env） | 构建机/客户机 |
| `pack-deploy.sh` | 打包部署套件（compose/nginx/配置模板/脚本），内部拷贝到客户机 | 构建机 |
| `bootstrap.sh` | 客户机建目录、铺配置模板、生成 .env | 客户机 |
| `update-backend.sh` | 覆盖代码 + 同步算子资源 + 重启 | 客户机 |
| `update-frontend.sh` | 覆盖 dist（不重启） | 客户机 |
| `docker-compose.yml` | 编排（postgres + app） | 客户机 |
| `nginx.conf` | 前端 + `/api/piflow/v1` 同源反代 + SSE 规则 | 客户机 |
| `config.example/` | 6 个配置模板 | 客户机 |
| `.env.example` | 镜像 tag、端口、模型 Key | 客户机 |

## 2. 客户机目录结构

```
/data/piflow/zdhlsxbp/
├── app/            后端源码           -> /opt/flow-deepagents
├── dist/           前端产物           -> /usr/share/nginx/html（只读）
├── config/         客户配置           -> /opt/flow-deepagents/config（只读）
├── workspace/      用户数据
├── storage/        图标等静态文件
├── logs/           应用日志
├── postgres-data/  数据库数据
├── backup/         更新前自动备份
├── docker-compose.yml
├── nginx.conf
└── .env
```

容器：`piflow-app-zdhlsxbp`、`piflow-postgres-zdhlsxbp`，网络 `piflow-zdhlsxbp-net`。
对外端口：宿主机 `5177`（可用 `.env` 的 `APP_PORT` 改）→ 容器 `5174`。

## 3. 构建机：镜像 + 后端包 + 前端包 + 套件包

### 3.1 运行时镜像（两套服务可共用，仅依赖变化时重建）

```bash
cd <仓库根目录>
bash docker/deploy/zdhlsxbp/build-runtime-image.sh 20261216
```

要求构建机能访问 PyPI 与 `download.pytorch.org`（CPU 版 torch）。

### 3.2 后端代码包

```bash
cd <仓库根目录>          # 两套服务后端统一使用 dev 分支
git fetch origin && git checkout dev && git pull
bash docker/deploy/zdhlsxbp/pack-backend.sh
# 产物：/home/renhao/piflow/piflow-dev/packs/piflow-app-zdhlsxbp-<时间>.tar.gz
# 也可直接复用 znbpzs 打出同内容的包（脚本不校验包名前缀）
```

- 自动排除：`docs/`、`vue-web/`、`workspace` 运行数据、`config/`、`.git`、`scientific_agents/models`、缓存与日志；
- 自动保留：`workspace/skills`、`workspace/online`、`workspace/dag_system_node`、`workspace/menu`；
- 包内附 `DEPLOY_INFO.txt`（分支、commit、打包时间、未提交改动清单）；
- 未提交的改动也会进包，打包前会打印工作区状态，注意确认。

### 3.3 前端 dist 包（可跳过）

前端同事按 `docs/前端打包交付说明.md` 产出 dist 后：

```bash
bash docker/deploy/zdhlsxbp/pack-frontend.sh /path/to/dist
# 产物：/home/renhao/piflow/piflow-dev/packs/piflow-dist-zdhlsxbp-<时间>.tar.gz
```

会删除 `BUILD_INFO.txt`、`*.map`、`.env*`，并检查绝对 IP 与 `/api/piflow/v1` 前缀。

前端已直接提供 `piflow-dist-*.tar.gz`（根目录含 `index.html`）时可跳过本步，直接用于第 4 节；
`update-frontend.sh` 兼容外层多一层 `dist/` 的包，并会自动删除 `BUILD_INFO.txt`。
自动化流水线的前端包通常命名如 `piflow-dist-ylk-dev_baseChemical-ylk-<日期>.tar.gz`，可直接使用，不必改成 `piflow-dist-zdhlsxbp-*`。

### 3.4 部署套件包

```bash
bash docker/deploy/zdhlsxbp/pack-deploy.sh
# 产物：/home/renhao/piflow/piflow-dev/packs/piflow-deploy-zdhlsxbp-<时间>.tar.gz
# 内含 compose / nginx.conf / config 模板 / .env 模板 / 全部脚本
```

客户机与构建机不直连，套件包、后端代码包、前端包**分别内部拷贝**到客户机（不使用 scp / 外网）；
前端包由前端同事单独交付，与后端分支无关。客户机按第 4 节执行。

## 4. 客户机：首次部署

> 顺序：**建工具箱并放包 → 解压套件 → 初始化 → 填配置 → 放代码/前端 → 启动 → 验证**。

```bash
# 0) 前置：先建工具箱目录并放入三件套（部署套件 / 后端包 / 前端包），镜像已 pull 或 load
mkdir -p /data/piflow/zdhlsxbp-deploy

# 1) 解压套件
tar xzf /data/piflow/zdhlsxbp-deploy/piflow-deploy-zdhlsxbp-*.tar.gz -C /data/piflow/zdhlsxbp-deploy
DPL_ZDH=/data/piflow/zdhlsxbp-deploy   # 本服务专用变量，另一套用 DPL_ZNBPZS，不要复用
echo "$DPL_ZDH"
ls "$DPL_ZDH"

# 2) 初始化目录（可重复执行，不覆盖已有配置）
bash "$DPL_ZDH/bootstrap.sh" /data/piflow/zdhlsxbp

# 3) 填配置
vi /data/piflow/zdhlsxbp/.env                 # APP_IMAGE、APP_PORT(5177)、DEEPSEEK_API_KEY
vi /data/piflow/zdhlsxbp/config/llm.yaml      # provider 与 Key 对应
vi /data/piflow/zdhlsxbp/config/app.yaml      # 对接系统地址（minio/corpus 等）
vi /data/piflow/zdhlsxbp/config/database.yaml # host 必须是 postgres

# 4) 放代码与前端（直接用工具箱里的包）
bash "$DPL_ZDH/update-backend.sh"  "$DPL_ZDH"/piflow-app-zdhlsxbp-*.tar.gz /data/piflow/zdhlsxbp
bash "$DPL_ZDH/update-frontend.sh" "$DPL_ZDH"/piflow-dist-*.tar.gz          /data/piflow/zdhlsxbp

# 5) 启动
cd /data/piflow/zdhlsxbp
docker compose up -d
docker compose ps
docker compose logs --tail 60 app
```

**镜像版本只在一个地方改**：`/data/piflow/zdhlsxbp/.env` 的 `APP_IMAGE`。
改完后必须 `docker compose pull app && docker compose up -d app`（`restart` 不会换镜像）；
离线环境先 `docker load`，再把 `APP_IMAGE` 写成加载后的本地 tag；回滚把 tag 改回旧的即可。

首次启动会自动建表（数据源、S3、MySQL 等表在首次调用时 `CREATE TABLE IF NOT EXISTS`），无需手工迁移。

### 从旧镜像模式迁移（保留数据）

前提：旧库镜像必须同为 postgres 15，物理拷贝不跨大版本：

```bash
docker inspect <旧pg容器> --format '{{.Config.Image}}'
```

```bash
# 1) 停旧容器（不要 down -v），确认旧库已停止写入
docker stop piflow-app-znbp piflow-postgres-znbp

# 2) 建新目录（普通用户即可；$DPL_ZDH 为部署套件解压目录）
bash "$DPL_ZDH/bootstrap.sh" /data/piflow/zdhlsxbp

# 3) 搬数据库：postgres 数据目录属主是容器内 uid 999，
#    必须用 root 并保留数字属主，否则会 Permission denied 或起不来
sudo rsync -aHAX --numeric-ids <旧POSTGRES_DATA>/ /data/piflow/zdhlsxbp/postgres-data/
sudo chown -R 999:999 /data/piflow/zdhlsxbp/postgres-data
sudo chmod 700 /data/piflow/zdhlsxbp/postgres-data

# 4) 其余目录普通用户即可
rsync -a <旧workspace>/ /data/piflow/zdhlsxbp/workspace/
rsync -a <旧storage>/   /data/piflow/zdhlsxbp/storage/
cp -a <旧docker/config>/*.yaml /data/piflow/zdhlsxbp/config/
```

跨版本或换过镜像（uid 不一致）时，改用逻辑备份更稳：

```bash
# 旧库临时启动后导出
docker start piflow-postgres-znbp
docker exec piflow-postgres-znbp pg_dump -U piflow -d piflow > /tmp/piflow.sql

# 新库启动后导入
docker compose up -d postgres
docker exec -i piflow-postgres-zdhlsxbp psql -U piflow -d piflow < /tmp/piflow.sql
```

注意：

- `postgres-data` 内文件属主为 `999:999`，`rm -rf` / `mv` / `rsync` 不加 `sudo` 会 Permission denied，属正常现象；
- 不要把属主改回登录用户，否则 postgres 报 `data directory has wrong ownership` 并反复重启；
- 迁移数据目录时，compose 里 `POSTGRES_DB/USER/PASSWORD` 只在首次初始化生效，**必须与旧库一致**
  （以旧 `database.yaml` 为准），否则 app 连接失败；
- `config/database.yaml` 的 `host` 要改成 compose 服务名 `postgres`；
- 严禁容器运行中拷贝数据目录，必须先 `stop`；
- 旧目录确认无用后再删：`sudo rm -rf <旧POSTGRES_DATA>`；
- 旧容器与旧镜像先保留，验证稳定后再清理。

## 5. 日常更新

| 改动 | 操作 | 是否重启 |
|---|---|---|
| 前端 | `update-frontend.sh` + 浏览器强刷 | 否 |
| 后端代码/提示词/算子 | `update-backend.sh`（自动重启） | 是（秒级） |
| 配置 | 改 `config/*.yaml` 后 `docker compose restart app` | 是 |
| 依赖 `requirements.txt` | 重建镜像 → push → 改 `.env` 的 `APP_IMAGE` → `docker compose pull app && docker compose up -d app` | 重建容器 |

### 5.1 单独更新后端

```bash
cd /data/piflow/zdhlsxbp
bash "$DPL_ZDH/update-backend.sh" "$DPL_ZDH"/piflow-app-zdhlsxbp-*.tar.gz /data/piflow/zdhlsxbp
```

备份到 `backup/app-<时间>.tar.gz`；覆盖 `app/` 并镜像同步 `workspace/{skills,online,dag_system_node,menu}`；自动重启。

### 5.2 单独更新前端

```bash
cd /data/piflow/zdhlsxbp
bash "$DPL_ZDH/update-frontend.sh" "$DPL_ZDH"/piflow-dist-*.tar.gz /data/piflow/zdhlsxbp
```

备份到 `backup/dist-<时间>.tar.gz`；只清空 `dist/` 内容；**无需重启**，浏览器强刷。

### 5.3 容器启停与日志

```bash
cd /data/piflow/zdhlsxbp

docker compose ps                      # 状态 / 健康检查
docker compose up -d                   # 启动全部
docker compose up -d app               # 只启动或重建 app
docker compose stop app                # 停 app（保留 postgres）
docker compose restart app             # 重启 app（改 config 后）
docker compose down                    # 删除容器（数据保留）
# 严禁 docker compose down -v         # 会删库

docker compose logs -f --tail 100 app
docker exec -it piflow-app-zdhlsxbp bash
docker exec -it piflow-postgres-zdhlsxbp psql -U piflow -d piflow
```

改 `.env` 的 environment/端口需 `docker compose up -d app`，仅 `restart` 不生效。

## 6. 回滚

| 场景 | 操作 |
|---|---|
| 前端异常 | 解压 `backup/dist-*.tar.gz` 到 dist 后强刷 |
| 后端异常 | 解压 `backup/app-*.tar.gz` 覆盖 app 后 `docker compose restart app` |
| 镜像异常 | `.env` 改回旧 tag，`docker compose pull app && up -d app` |

## 7. 验证

```bash
cd /data/piflow/zdhlsxbp
curl -s -o /dev/null -w 'ui:%{http_code}\n'      http://127.0.0.1:5177/
curl -s -o /dev/null -w 'api:%{http_code}\n'     http://127.0.0.1:5177/api/piflow/v1/
curl -s -o /dev/null -w 'storage:%{http_code}\n' http://127.0.0.1:5177/storage/icon/logo.png
docker compose logs --tail 50 app | grep -E 'Application startup complete|Uvicorn running'
docker exec piflow-app-zdhlsxbp ls /opt/flow-deepagents/workspace/skills | wc -l
docker exec piflow-app-zdhlsxbp sh -c 'curl -s http://127.0.0.1:8081/openapi.json | grep -c getTaskByThread'
```

浏览器：F12 → Network 过滤 404，走一遍「登录 → 打开/新建工作流 → 拖拽算子 → 保存 → 运行 → 查看结果」，
预期无 404（若出现 `/dataspace/...`、`/s3/...` 的 404，说明打开了未启用的数据源功能，属预期）。

## 8. 已知坑

1. **不要 `docker compose down -v`**：会删除数据库数据。
2. **不要 `rm -rf dist`**：dist 是 bind mount 源，删目录会让 nginx 403，只能清空内容（脚本已处理）。
3. **浏览器缓存**：dist 文件名可能不变，必须 `Ctrl+Shift+R`。
4. **改 `.env` 的 environment 需 `up -d app`**，仅 `restart` 不生效；端口变更同理（Docker 不支持热加端口）。
5. **SELinux**：`postgres-data` 已带 `:z`；若宿主机为 Enforcing 且仍报权限，检查挂载标签。
6. **容器反复重启且无日志**：放开 compose 里的 `security_opt: [seccomp:unconfined]`。
7. **前端包不要包含绝对地址**：`VITE_API_BASE=/api/piflow/v1`、`VITE_PREFIX_BASE` 留空，dist 才能一套包通用。
8. **附件上传 413**：`nginx.conf` 已设 `client_max_body_size 200m`，若客户另有前置网关需同步放宽。
9. **新增 SSE 接口**：nginx 需要加同样的无缓冲 location，否则前端会“卡住不吐字”。
10. **`workspace/skills`、`online`、`dag_system_node`、`menu` 以发布包为准镜像覆盖**（`rsync --delete`，新版删除的算子会一并移除）；`workspace` 其余运行数据（temp/users/outputs/artifacts/conversation_history/dataset）不会被触碰。该服务未开放算子生成，故可用 `--delete`；若以后开放，需去掉该参数改为增量覆盖。
11. **脚本换行符**：若在 Linux 报 `$'\r': command not found`，说明文件被转成 CRLF，执行 `sed -i 's/\r$//' *.sh` 修正。
12. **config 模板里的内网地址**：`config.example/app.yaml` 沿用现有部署包的默认值，仅为保证启动不报错；部署到新客户时按实际环境替换。
13. **`postgres-data` 属主是 `999:999`**：普通用户删不掉也移不动，需 `sudo rm -rf` / `sudo mv`；迁移见第 4 节的 `sudo rsync -aHAX --numeric-ids` + `chown -R 999:999`，改回本人属主会导致 postgres 无法启动。

## 9. 与智能编排助手（znbpzs）的区别

两套服务**代码与运行时镜像完全相同**，只有标识与端口不同，各自一套部署目录，互不影响：

| 项 | 智能编排助手 | 自动化编排流水线（本目录） |
|---|---|---|
| 部署套件目录 | `docker/deploy/znbpzs/` | `docker/deploy/zdhlsxbp/` |
| 客户机运行目录 | `/data/piflow/znbpzs/` | `/data/piflow/zdhlsxbp/` |
| 客户机工具箱 | `/data/piflow/znbpzs-deploy/` | `/data/piflow/zdhlsxbp-deploy/` |
| 容器名 | `piflow-app-znbpzs` / `piflow-postgres-znbpzs` | `piflow-app-zdhlsxbp` / `piflow-postgres-zdhlsxbp` |
| Docker 网络 | `piflow-znbpzs-net` | `piflow-zdhlsxbp-net` |
| 宿主机端口 | 5179 | 5177 |
| 包名前缀 | `piflow-app-znbpzs-*` / `piflow-dist-znbpzs-*` / `piflow-deploy-znbpzs-*` | `piflow-app-zdhlsxbp-*` / `piflow-dist-zdhlsxbp-*` / `piflow-deploy-zdhlsxbp-*` |
| 前端来源 | 前端同事按智能编排定制 | 前端同事按自动化流水线定制（如 `piflow-dist-ylk-*.tar.gz`） |
| 后端代码 | 当前 `dev` 分支 | 当前 `dev` 分支（同一份） |
| 配置目录 | `/data/piflow/znbpzs/config` + `.env` | `/data/piflow/zdhlsxbp/config` + `.env` |

共用部分：运行时镜像 `piflow-run:<tag>`、postgres 镜像、部署脚本逻辑、后端代码包（内容相同，可直接复用）。

**配置完全独立**：两套各有一份 `config/*.yaml` 与 `.env`，大模型 provider/Key、对接地址、`APP_PORT`、
数据库容器与数据目录都各自独立，不共用任何文件。修改本服务配置不影响另一套。

注意事项：

- 两套服务的前端**不要混用**，UI 与路由不同；
- 同名端口不能重复映射，`APP_PORT` 必须错开；
- `packs/` 目录里两套包共存时，靠文件名前缀区分；
- 旧部署的容器名是 `piflow-app-zdh` / `piflow-postgres-zdh`，迁移到本套件后容器名会变为 `*-zdhlsxbp`，旧容器验证稳定后再删。
