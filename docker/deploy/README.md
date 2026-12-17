# 外部署操作手册（两套服务）

> 形态：运行时镜像只装依赖，代码 / 前端 / 配置 / 数据全部挂载。
> 两套服务共用同一个运行时镜像与部署脚本，**只有标识和端口不同**：

| 项 | 智能编排助手 | 自动化编排流水线 |
|---|---|---|
| 套件目录 | `docker/deploy/znbpzs/` | `docker/deploy/zdhlsxbp/` |
| 组件说明 | `docker/deploy/znbpzs/README.md` | `docker/deploy/zdhlsxbp/README.md` |
| 客户机运行目录 | `/data/piflow/znbpzs/` | `/data/piflow/zdhlsxbp/` |
| 客户机工具箱 | `/data/piflow/znbpzs-deploy/` | `/data/piflow/zdhlsxbp-deploy/` |
| 容器名 | `piflow-app-znbpzs` / `piflow-postgres-znbpzs` | `piflow-app-zdhlsxbp` / `piflow-postgres-zdhlsxbp` |
| 网络 | `piflow-znbpzs-net` | `piflow-zdhlsxbp-net` |
| 宿主机端口 | 5179 | 5177 |
| 包名前缀 | `piflow-{app,dist,deploy}-znbpzs-*` | `piflow-{app,dist,deploy}-zdhlsxbp-*` |
| 后端代码 | 当前 `dev` 分支 | 当前 `dev` 分支（同一份） |
| 配置目录 | `/data/piflow/znbpzs/config` + `.env` | `/data/piflow/zdhlsxbp/config` + `.env` |

> 本文正文以**智能编排助手**为例；部署另一套时，把命令里的 `znbpzs` 换成 `zdhlsxbp`、`5179` 换成 `5177` 即可，
> 各服务的定制差异见上表对应目录的 README。

**两套服务的配置完全独立，不共用任何文件**：

- 各自一份 `config/*.yaml`（大模型 provider、Key、对接地址可不同）与 `.env`（`APP_PORT`、`APP_IMAGE`、API Key）；
- 各自一个 postgres 容器和数据目录，互不访问；
- 只共用**运行时镜像**与**后端代码包**：两套后端都是当前 `dev` 分支代码，内容相同，
  可以直接把同一份 `piflow-app-*.tar.gz` 分别给两套用（脚本不校验包名前缀）；
- 前端包不同（各自由前端同事定制），不要混用。

---

## 0. 文件归属：放哪、进不进 git、进不进后端包

| 文件 | 仓库位置 | 进 git | 进后端代码包 | 客户机最终位置 |
|---|---|---|---|---|
| `Dockerfile.runtime`、`start-app.sh` | `docker/deploy/znbpzs/` | ✅ | ❌ | 不进客户机（已打进镜像） |
| `nginx.conf`、`docker-compose.yml` | `docker/deploy/znbpzs/` | ✅ | ❌ | `/data/piflow/znbpzs/` |
| `config.example/`（6 个 yaml） | `docker/deploy/znbpzs/config.example/` | ✅ | ❌ | `/data/piflow/znbpzs/config/`（bootstrap 复制） |
| `.env.example` | `docker/deploy/znbpzs/.env.example` | ✅ | ❌ | `/data/piflow/znbpzs/.env`（bootstrap 复制） |
| 6 个脚本（build / pack-backend / pack-frontend / pack-deploy / update / bootstrap） | `docker/deploy/znbpzs/` | ✅ | ❌ | 任意目录（用参数指定部署目录） |
| `README.md`、本手册 | `docker/deploy/` | ✅ | ❌ | 不需要 |

结论：

1. **`docker/deploy/` 整个目录都入库**，它是运维资产，不是运行时代码：
   ```bash
   git add docker/deploy
   git commit -m "add znbpzs deploy kit"
   ```
2. **部署文件不随后端代码包发布**：`pack-backend.sh` 里已写死 `--exclude='./docker/deploy'`，
   所以客户机 `app/` 里不会出现部署目录，也不会覆盖服务器上已有的脚本。
3. `*.example` 只是模板：**不要**在客户机上直接改 `config.example/`、`.env.example`；
   正式生效的是 `bootstrap.sh` 复制出来的 `config/` 和 `.env`。
4. `.gitignore` 目前忽略 `.env` 但不忽略 `.env.example`（已验证），可以正常入库。
5. 以上规则对 `znbpzs` 与 `zdhlsxbp` 完全相同，只是目录名、包名前缀、端口不同（见顶部对照表）。

---

## 1. 三个位置的概念

| 角色 | 路径 | 说明 |
|---|---|---|
| 构建机 | 仓库克隆目录（如 `/home/renhao/piflow/piflow-bpzs/flow-deepagents`） | 有 `docker/deploy`，负责打镜像、打代码包、整理前端包 |
| 客户机运行目录 | `/data/piflow/znbpzs/` | **唯一长期运行目录**：app/dist/config/workspace/storage/logs/postgres-data/backup + compose + nginx.conf + .env |
| 客户机工具箱 | `/data/piflow/znbpzs-deploy/` | 只有脚本和模板；解压/覆盖完的压缩包也放这里，用完删除 |

> **客户机上只保留两个目录**：运行目录 + 工具箱。
> 三个包（部署套件、后端代码包、前端包）直接放进工具箱目录，不再需要 `/data/transfer` 这类中转目录；用完删包。
> 旧环境目录在验证通过后即可删除，`backup/` 在运行目录内，不额外占地方。

---

## 2. 构建机：镜像 + 三个包（后端 / 前端 / 套件）

### 2.1 前置检查

```bash
docker version                  # 20.10+
docker compose version          # v2（旧版命令为 docker-compose）
df -h /var/lib/docker           # 运行时镜像约 4~6GB，预留空间
ss -lntp | grep -E ':5179|:5174'   # 端口占用检查
# 构建机需能访问 PyPI 与 download.pytorch.org（CPU 版 torch）
```

### 2.2 打运行时镜像

```bash
cd /home/renhao/piflow/piflow-dev/flow-deepagents/
git fetch origin && git checkout dev && git pull

docker build -f docker/deploy/znbpzs/Dockerfile.runtime -t piflow-run:20261216d .
# 等价：bash docker/deploy/znbpzs/build-runtime-image.sh 20261216（build + tag + push 一步完成）
```

构建机是 ARM 时加 `--platform linux/amd64`（客户机为 x86）。

### 2.3 登录阿里云并推送镜像

```bash
# 内部账号（仅内网使用）
docker login --username=piper0315 --password='Tianyao0315@' registry.cn-hangzhou.aliyuncs.com

docker tag  piflow-run:20261216d registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216d
docker push registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216d

# 只同步 latest（不重打镜像）
docker tag    registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216d \
              registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:latest
docker push   registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:latest

docker images | grep piflow-run
```

### 2.4 打后端代码包

两套服务后端都用当前 `dev` 分支代码，**打一次即可复用**（包名只影响文件前缀，脚本不校验）：

```bash
git checkout dev && git pull
bash docker/deploy/znbpzs/pack-backend.sh
# 产物：/home/renhao/piflow/piflow-dev/packs/piflow-app-znbpzs-<时间>.tar.gz（内含 DEPLOY_INFO.txt）
# 另一套服务可直接使用同一个包，或执行 docker/deploy/zdhlsxbp/pack-backend.sh 生成 zdhlsxbp 前缀的同内容包
```

### 2.5 整理前端包(可跳过)

```bash
bash docker/deploy/znbpzs/pack-frontend.sh /path/to/dist
# 产物：/home/renhao/piflow/piflow-dev/packs/piflow-dist-znbpzs-<时间>.tar.gz
```

> 前端如果直接给了 `piflow-dist-*.tar.gz`，**可以跳过这一步**，直接进 3.4 使用。
> 前提是包内根目录有 `index.html`（`tar tzf 包 | head` 确认）；`update-frontend.sh`
> 会自动兼容外层多一层 `dist/` 的情况，并删掉 `BUILD_INFO.txt`。
> 跳过后建议自查：`tar tzf 包 | grep -E '\.map$|\.env|BUILD_INFO'` 应无输出。

> `pack-backend.sh` 会把未提交改动一起打包，并在开头打印工作区状态；只想要干净包就先 `git status` 确认。

### 2.6 打包部署套件（交付用）

```bash
bash docker/deploy/znbpzs/pack-deploy.sh
# 产物：/home/renhao/piflow/piflow-dev/packs/piflow-deploy-znbpzs-<时间>.tar.gz
# 内含 compose / nginx.conf / config 模板 / .env 模板 / 全部脚本
```

### 2.7 运行时镜像离线交付（客户机拉不到镜像仓库时）

```bash
# 构建机（app 镜像 + postgres 镜像都要带上）
docker save piflow-run:20261216d | gzip > /tmp/piflow-run-20261216d.tar.gz
docker save registry.cn-hangzhou.aliyuncs.com/cnic-piflow/postgres:15 | gzip > /tmp/piflow-postgres-15.tar.gz
# 与交付包一起内部拷贝到客户机

# 客户机
gunzip -c piflow-run-20261216d.tar.gz | docker load
gunzip -c piflow-postgres-15.tar.gz  | docker load
```

`docker load` 后 `.env` 里 `APP_IMAGE` 直接写本地 tag（如 `piflow-run:20261216d`），compose 不会再去远端拉取。

---

## 3. 客户机：首次部署（全新环境）

> 顺序不能乱：**建目录 → 放包 → 解压套件 → 初始化 → 填配置 → 放代码/前端 → 启动 → 验证**。

### 3.0 前置准备

| 需要 | 说明 |
|---|---|
| 运行时镜像 | 能访问阿里云就 `docker pull`；否则先内部拷贝镜像包再 `docker load`（见 2.7） |
| 部署套件包 | `piflow-deploy-znbpzs-*.tar.gz` |
| 后端代码包 | `piflow-app-znbpzs-*.tar.gz`（两套服务可共用同一份） |
| 前端包 | 前端同事提供（如 `piflow-dist-*.tar.gz`），与后端包无关 |
| 端口 | 默认 5179，被占用则改 `.env` 的 `APP_PORT` |

```bash
# 1) 先建工具箱目录，再把三个包内部拷贝进去
mkdir -p /data/piflow/znbpzs-deploy
ls /data/piflow/znbpzs-deploy/          # 应能看到三个包

# 2) 镜像准备（二选一）
docker pull registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216d
docker pull registry.cn-hangzhou.aliyuncs.com/cnic-piflow/postgres:15
# 或：gunzip -c piflow-run-20261216d.tar.gz | docker load

# 3) 端口占用检查
ss -lntp | grep 5179 || echo "5179 可用"

# 4) 工具箱变量必须按服务区分！同一终端部署两套时不要复用同一个变量
DPL_ZNBPZS=/data/piflow/znbpzs-deploy
# 另一套：DPL_ZDH=/data/piflow/zdhlsxbp-deploy
echo "$DPL_ZNBPZS"      # 部署前确认指向的是当前服务的工具箱
```

> 部署任何命令前先 `echo $DPL_ZNBPZS`（zdh 为 `$DPL_ZDH`），跑错变量会把前端/代码覆盖到另一套服务目录，
> 这也是两套服务最容易被误操作的地方。

### 3.1 解压部署套件

```bash
tar xzf /data/piflow/znbpzs-deploy/piflow-deploy-znbpzs-*.tar.gz -C /data/piflow/znbpzs-deploy
DPL_ZNBPZS=/data/piflow/znbpzs-deploy
ls "$DPL_ZNBPZS"        # bootstrap.sh update-*.sh docker-compose.yml nginx.conf config.example ...
```

### 3.2 初始化运行目录

```bash
bash "$DPL_ZNBPZS/bootstrap.sh" /data/piflow/znbpzs
```

会创建 `app/ dist/ config/ workspace/ storage/ logs/ postgres-data/ backup/`，
补齐 6 个配置模板、`.env`、`docker-compose.yml`、`nginx.conf`；已有的文件不覆盖。

### 3.3 填配置

```bash
vi /data/piflow/znbpzs/.env              # 见下方「镜像版本修改位置」
vi /data/piflow/znbpzs/config/llm.yaml   # provider 必须与 .env 里的 Key 对应
vi /data/piflow/znbpzs/config/app.yaml   # 对接系统地址（minio/corpus 等），按客户环境改
vi /data/piflow/znbpzs/config/database.yaml   # host 必须是 postgres（compose 服务名）
```

**镜像版本在哪里改（唯一入口）**

| 项 | 位置 / 做法 |
|---|---|
| 镜像 tag | `/data/piflow/znbpzs/.env` 的 `APP_IMAGE=registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:<tag>` |
| 离线环境 | 先 `docker load`，`APP_IMAGE` 写本地 tag（如 `piflow-run:20261216d`） |
| 生效方式 | `docker compose pull app && docker compose up -d app`（改 tag 必须 `up -d`，`restart` 不生效） |
| 回滚 | 把 `APP_IMAGE` 改回旧 tag，再 `up -d app` |

### 3.4 放代码与前端

```bash
bash "$DPL_ZNBPZS/update-backend.sh"  "$DPL_ZNBPZS"/piflow-app-znbpzs-*.tar.gz /data/piflow/znbpzs
bash "$DPL_ZNBPZS/update-frontend.sh" "$DPL_ZNBPZS"/piflow-dist-*.tar.gz        /data/piflow/znbpzs
```

### 3.5 启动

```bash
cd /data/piflow/znbpzs
docker compose config >/dev/null && echo "compose 校验通过"
docker compose up -d
docker compose ps
docker compose logs --tail 60 app
```

首次启动会自动建表，不需要手工迁移。

### 3.6 验证

```bash
curl -s -o /dev/null -w 'ui:%{http_code}\n'      http://127.0.0.1:5179/
curl -s -o /dev/null -w 'api:%{http_code}\n'     http://127.0.0.1:5179/api/piflow/v1/
curl -s -o /dev/null -w 'storage:%{http_code}\n' http://127.0.0.1:5179/storage/icon/logo.png
docker compose logs --tail 50 app | grep -E 'Application started|Uvicorn running'
```

浏览器 F12 过滤 404，走一遍主流程，预期无 404。

### 3.7 清理

```bash
rm -f "$DPL_ZNBPZS"/*.tar.gz        # 压缩包用完即删，工具箱只留脚本与模板
```

### 3.8 旧版本迁移（保留历史数据）

> 与首次部署的区别：`/data/piflow/znbpzs` 里已经有旧数据，**先迁数据、再放代码**，
> 且 `postgres-data` 必须 root 拷贝并保留 999 属主。

```bash
# ① 解压套件 + 初始化目录（此时新容器还没起，不会影响旧环境）
mkdir -p /data/piflow/znbpzs-deploy
tar xzf /data/piflow/znbpzs-deploy/piflow-deploy-znbpzs-*.tar.gz -C /data/piflow/znbpzs-deploy
DPL_ZNBPZS=/data/piflow/znbpzs-deploy
bash "$DPL_ZNBPZS/bootstrap.sh" /data/piflow/znbpzs

# ② 停旧容器（不要 down -v）；确认旧库镜像同为 postgres 15
docker stop piflow-app-znbp piflow-postgres-znbp
docker inspect <旧pg容器> --format '{{.Config.Image}}'

# ③ 迁数据库：属主是容器内 uid 999，必须 root + 保留数字属主
sudo rsync -aHAX --numeric-ids <旧POSTGRES_DATA>/ /data/piflow/znbpzs/postgres-data/
sudo chown -R 999:999 /data/piflow/znbpzs/postgres-data
sudo chmod 700 /data/piflow/znbpzs/postgres-data

# ④ 迁其余目录（普通用户即可）
rsync -a <旧workspace>/ /data/piflow/znbpzs/workspace/
rsync -a <旧storage>/   /data/piflow/znbpzs/storage/
cp -a <旧docker/config>/*.yaml /data/piflow/znbpzs/config/

# ⑤ 对齐配置：host 必须是 postgres；账号密码必须与旧库一致
grep -E '^(host|port|user|password|name):' /data/piflow/znbpzs/config/database.yaml
#   迁移数据目录时 compose 的 POSTGRES_* 只在首次初始化生效，以旧库为准

# ⑥ 放代码与前端（容器未起，脚本会提示用 up -d 启动）
bash "$DPL_ZNBPZS/update-backend.sh"  "$DPL_ZNBPZS"/piflow-app-znbpzs-*.tar.gz /data/piflow/znbpzs
bash "$DPL_ZNBPZS/update-frontend.sh" "$DPL_ZNBPZS"/piflow-dist-*.tar.gz        /data/piflow/znbpzs

# ⑦ 启动并验证（同 3.5 / 3.6），验证通过后再删除旧容器与旧目录
```

跨版本或 uid 不一致时改用逻辑备份：旧库 `pg_dump -U piflow -d piflow > /tmp/piflow.sql`，
新库起来后 `docker exec -i piflow-postgres-znbpzs psql -U piflow -d piflow < /tmp/piflow.sql`。
细节见 `docker/deploy/znbpzs/README.md` 第 4 节。

### 3.9 旧库表结构不一致时（仅迁移执行一次）

**现象**：启动日志或任务运行报
`psycopg2.errors.UndefinedColumn: column "software_key" of relation "chemical_node_software_instances" does not exist`。

**原因**：旧库里的表由老版本代码创建，新版本 `CREATE TABLE IF NOT EXISTS` 不会给已存在的表补列。

**处理**（先停 app，删表后由启动逻辑自动重建新结构）：

```bash
cd /data/piflow/znbpzs
docker compose stop app

docker exec -i piflow-postgres-znbpzs psql -U piflow -d piflow <<'SQL'
DROP TABLE IF EXISTS chemical_node_running_jobs;
DROP TABLE IF EXISTS chemical_node_software_instances;
DROP TABLE IF EXISTS chemical_nodes;
SQL

docker compose up -d app
docker compose logs --tail 60 app | grep -i 'chemical\|error'
```

- 库名以 `config/database.yaml` 的 `name` 为准（两套外部署默认 `piflow`），**不要照抄化工环境的 `mydb-chemdc`**；
- 只删化学节点缓存表，不涉及会话/任务/数据集；重启后按 `config` 重新同步节点；
- 脚本使用 `IF EXISTS`，幂等；**只对旧库迁移执行一次**，全新部署不需要，后续升级也不用再执行；
- 若还有别的表报缺列，先 `docker exec -it ... psql -c '\d 表名'` 确认，再决定删表重建或 `ALTER TABLE ... ADD COLUMN`。
- 脚本文件：`docker/deploy/drop_chemical_tables.sql`（可直接拷到客户机执行）。

---

## 4. 日常运维（客户机）

> 以下命令默认在 `/data/piflow/znbpzs` 执行，工具箱记为 `DPL_ZNBPZS=/data/piflow/znbpzs-deploy`。

### 4.1 单独更新后端（代码 / 提示词 / 算子）

```bash
cd /data/piflow/znbpzs
bash "$DPL_ZNBPZS/update-backend.sh" "$DPL_ZNBPZS"/piflow-app-znbpzs-*.tar.gz /data/piflow/znbpzs
```

- 自动备份到 `backup/app-<时间>.tar.gz`；
- 覆盖 `app/`，并镜像同步 `workspace/{skills,online,dag_system_node,menu}`（含删除）；
- 自动 `restart app`，末尾打印 40 行日志；
- 不碰 `config/ workspace` 运行数据、`storage`、`logs`、数据库。

### 4.2 单独更新前端

```bash
cd /data/piflow/znbpzs
bash "$DPL_ZNBPZS/update-frontend.sh" "$DPL_ZNBPZS"/piflow-dist-*.tar.gz /data/piflow/znbpzs
```

- 自动备份到 `backup/dist-<时间>.tar.gz`；
- 只清空 `dist/` 内容再覆盖，不删除 `dist` 目录本身；
- **不需要重启容器**，浏览器 `Ctrl+Shift+R` 强刷。

### 4.3 容器启停与日志

```bash
cd /data/piflow/znbpzs

docker compose ps                     # 查看状态与健康检查
docker compose up -d                  # 启动全部（postgres + app）
docker compose up -d app              # 只启动 / 重建 app
docker compose stop app               # 停 app（postgres 继续跑）
docker compose stop                   # 停全部（数据保留）
docker compose restart app            # 重启 app（改 config/*.yaml 后用这个）
docker compose down                   # 停止并删除容器（数据保留）
# 严禁 docker compose down -v        # 会删除数据库数据！

docker compose logs -f --tail 100 app # 跟踪日志
docker compose logs --tail 100 postgres
docker exec -it piflow-app-znbpzs bash                 # 进容器
docker exec -it piflow-postgres-znbpzs psql -U piflow -d piflow   # 进数据库
```

### 4.4 配置变更

改 `/data/piflow/znbpzs/config/*.yaml` 或 `nginx.conf` 后：

```bash
docker compose restart app      # config 生效
docker compose up -d app        # 改了 .env 的 environment / 端口才需要
```

### 4.5 镜像升级（依赖变化时）

```bash
# 构建机：重打并推送新 tag
bash docker/deploy/znbpzs/build-runtime-image.sh 20261216e

# 客户机：切 tag 并重建 app 容器
sed -i 's#^APP_IMAGE=.*#APP_IMAGE=registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216e#' /data/piflow/znbpzs/.env
cd /data/piflow/znbpzs && docker compose pull app && docker compose up -d app
```

离线环境先用 `docker load` 导入新镜像，`.env` 写本地 tag。旧镜像确认稳定后再 `docker rmi`。

### 4.6 回滚

| 场景 | 操作 |
|---|---|
| 前端异常 | `tar xzf backup/dist-<时间>.tar.gz -C dist`，浏览器强刷 |
| 后端异常 | `tar xzf backup/app-<时间>.tar.gz -C .`，`docker compose restart app` |
| 镜像异常 | `.env` 改回旧 tag，`docker compose pull app && docker compose up -d app` |

> 每次更新同样是「构建机出新包（套件/后端包/前端包各自独立）→ 内部拷贝到客户机 → 解压或直接使用 → 执行 update-*」，不经过 scp / 外网。
> 前端包由前端同事单独交付，不随 dev 分支代码变化。

`update-backend.sh` 只镜像同步 `workspace/skills`、`online`、`dag_system_node`、`menu` 这 4 个目录（以发布包为准，含删除），
`workspace` 下 temp/users/outputs/artifacts/conversation_history/dataset 等运行数据不会被覆盖。

---

## 5. 注意事项

1. **禁止 `docker compose down -v`**：会删除数据库数据。
2. **不要 `rm -rf /data/piflow/znbpzs/dist`**：dist 是挂载源，删目录会导致 nginx 403，只能清空内容（脚本已处理）。
3. **改 `.env` 里的 environment 或端口**需要 `docker compose up -d app`，仅 `restart` 不生效。
4. **部署脚本与代码包分离**：日常更新不需要动工具箱；改了脚本就重新打套件包，解压覆盖工具箱目录即可。
5. **`config.example/app.yaml` 里的内网地址**是默认值，换客户要替换，否则相关对接功能不可用（但不影响启动）。
6. **镜像 tag 建议带日期**（如 `20261216`），保留上一版 tag 便于回滚；只改 tag 不必重打镜像。
7. **两套服务同时部署**：容器名、网络名已在 compose 中区分（`piflow-app-znbpzs` / `piflow-znbpzs-net`），端口用 `APP_PORT` 错开（如 5179 / 5177）；必要时用 `docker compose -p piflow-znbpzs up -d` 指定项目名。
8. **工具箱变量按服务区分**（本次已调整）：znbpzs 用 `DPL_ZNBPZS`，zdhlsxbp 用 `DPL_ZDH`；同一终端部署两套时不要复用同一个变量，执行前先 `echo $DPL_ZNBPZS` / `echo $DPL_ZDH` 确认指向，跑错会把代码或前端覆盖到另一套目录。
9. **阿里云推送失败**：先确认 `docker login` 的账号对 `cnic-piflow` 命名空间有写权限；客户机拉不到镜像时走 2.7 离线 `docker save` / `docker load`。
10. **`.gitignore` 当前忽略了 `vue-web/package-lock.json`**，这是前端 lock 无法入库、构建不可复现的原因；后续建议把该行去掉并提交 lock。
11. **`postgres-data` 属主是容器内 `999:999`**：普通用户 `rm -rf` / `mv` / `rsync` 会 Permission denied，需 `sudo`；迁移拷贝时用 `sudo rsync -aHAX --numeric-ids` 并 `chown -R 999:999`，不要改回登录用户，否则 postgres 报 `data directory has wrong ownership` 反复重启。
12. **旧库迁移后报 `column ... does not exist`**：执行 `docker/deploy/drop_chemical_tables.sql`（先 `stop app`，执行完 `up -d app`），见 3.9；只对迁移环境执行一次。
13. 其他排障（403/413/图标缺失/容器反复重启）见 `docker/deploy/znbpzs/README.md` 第 8 节。

---

## 6. 配置速查（交接必看）

> 总原则：**沿用客户旧环境的大模型、请求地址和 Key**，只改与容器化相关的地方（数据库 host、端口）。
> 所有配置文件都在 `/data/piflow/<服务>/config/`，`.env` 在同级目录；改完 `docker compose restart app`（`APP_IMAGE`/`APP_PORT` 除外，见下表）。

### 6.1 大模型（最常改）

| 要改什么 | 文件 | 键 |
|---|---|---|
| 使用哪个大模型 | `config/llm.yaml` | `llm.provider` + `llm.model` |
| 请求地址（对接 URL） | `config/llm.yaml` | `providers.<provider>.base_url`（填客户旧环境原来的地址） |
| Key 放在哪个环境变量 | `config/llm.yaml` | `providers.<provider>.api_key_env`（默认已配好，一般不用改） |
| Key 的值 | `.env` | 对应变量：`DEEPSEEK_API_KEY` / `DASHSCOPE_API_KEY` / `GLM_API_KEY` / `CSTCLOUD_API_KEY`，只填所用的那一个 |

三者必须对应：`llm.provider: deepseek` → 用 `providers.deepseek.base_url` → 读 `.env` 的 `DEEPSEEK_API_KEY`。
迁移时直接从旧环境拷 `llm.yaml`，再核对 `.env` 里 Key 与 provider 是否匹配即可。

### 6.2 其他配置

| 要改什么 | 文件 | 键 / 说明 |
|---|---|---|
| 数据库 | `config/database.yaml` | `host` 必须是 `postgres`；`name/user/password` 与旧库一致（迁移数据时尤其重要） |
| 对接系统地址 | `config/app.yaml` | `minio` / `juicefs` / `corpus_route` / `rustfs_admin` / `community_server` 的地址，按客户内网填 |
| MCP 服务 | `config/mcp_servers.yaml` | 各 server 的 `url` |
| OCR（MinerU） | `config/mineru.yaml` | `api_key` |
| 默认账号 | `config/default_user.yaml` | 仅全新部署生效；迁移旧库时以库内账号为准 |
| 宿主机端口 | `.env` | `APP_PORT`（改后需 `up -d app`） |

### 6.3 镜像版本

| 要改什么 | 文件 | 做法 |
|---|---|---|
| 运行时镜像 | `.env` | `APP_IMAGE=.../piflow-run:<tag>`，改后 `docker compose pull app && docker compose up -d app`（`restart` 不换镜像） |

### 6.4 旧环境迁移时的配置核对（三步）

```bash
cp -a <旧docker/config>/*.yaml /data/piflow/<服务>/config/      # 1) 先沿用旧配置
sed -i 's/^host:.*/host: postgres/' /data/piflow/<服务>/config/database.yaml   # 2) 只改数据库 host
diff <旧docker/config/llm.yaml> /data/piflow/<服务>/config/llm.yaml            # 3) 确认模型/地址未变
```

然后确认 `.env` 里填的是 `llm.yaml` 所选 provider 对应的 Key，`docker compose restart app` 生效。
