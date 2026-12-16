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

## 2. 构建机：镜像 + 两个包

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

docker build -f docker/deploy/znbpzs/Dockerfile.runtime -t piflow-run:20261216 .
# 等价：bash docker/deploy/znbpzs/build-runtime-image.sh 20261216（build + tag + push 一步完成）
```

构建机是 ARM 时加 `--platform linux/amd64`（客户机为 x86）。

### 2.3 登录阿里云并推送镜像

```bash
# 内部账号（仅内网使用）
docker login --username=piper0315 --password='Tianyao0315@' registry.cn-hangzhou.aliyuncs.com

docker tag  piflow-run:20261216 registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216
docker push registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216

# 只同步 latest（不重打镜像）
docker tag    registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216 \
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
docker save piflow-run:20261216 | gzip > /tmp/piflow-run-20261216.tar.gz
docker save registry.cn-hangzhou.aliyuncs.com/cnic-piflow/postgres:15 | gzip > /tmp/piflow-postgres-15.tar.gz
# 与交付包一起内部拷贝到客户机

# 客户机
gunzip -c piflow-run-20261216.tar.gz | docker load
gunzip -c piflow-postgres-15.tar.gz  | docker load
```

`docker load` 后 `.env` 里 `APP_IMAGE` 直接写本地 tag（如 `piflow-run:20261216`），compose 不会再去远端拉取。

---

## 3. 客户机：首次部署

```bash
# 3.0 三个包直接拷进工具箱目录（内部拷贝，不走 scp / 外网）
mkdir -p /data/piflow/znbpzs-deploy
# 放入：piflow-deploy-znbpzs-*.tar.gz、piflow-app-znbpzs-*.tar.gz、前端包
tar xzf /data/piflow/znbpzs-deploy/piflow-deploy-znbpzs-*.tar.gz -C /data/piflow/znbpzs-deploy
DPL=/data/piflow/znbpzs-deploy
ls "$DPL"         # bootstrap.sh update-*.sh docker-compose.yml nginx.conf config.example ...
```

```bash
# 3.1 前置：镜像到位（能访问阿里云就 pull，否则按 2.7 docker load）
docker compose version
docker pull registry.cn-hangzhou.aliyuncs.com/cnic-piflow/piflow-run:20261216
docker pull registry.cn-hangzhou.aliyuncs.com/cnic-piflow/postgres:15

# 3.2 建运行目录 + 铺模板（可重复执行，不覆盖已有配置）
bash "$DPL/bootstrap.sh" /data/piflow/znbpzs

# 注：迁移场景下 /data/piflow/znbpzs 已存在、只是缺 app/dist 时，
#     可跳过 bootstrap 直接 update-*（脚本会自动补 app、dist 目录）；
#     但 compose/nginx.conf/.env/config 仍需要 bootstrap 生成。

# 3.3 填配置
vi /data/piflow/znbpzs/.env              # APP_IMAGE 改成 2.3 推送的 tag；填 DEEPSEEK_API_KEY
vi /data/piflow/znbpzs/config/llm.yaml   # provider 必须与 Key 对应
vi /data/piflow/znbpzs/config/app.yaml   # 对接系统地址（minio/corpus 等），按客户环境改
# 5179 被占用时改 .env 的 APP_PORT（容器内固定 5174，不动）

# 3.4 用工具箱里的代码包与前端包覆盖
bash "$DPL/update-backend.sh"  "$DPL"/piflow-app-znbpzs-*.tar.gz /data/piflow/znbpzs
bash "$DPL/update-frontend.sh" "$DPL"/piflow-dist-*.tar.gz        /data/piflow/znbpzs
# 前端包可以是前端同事直接给的 tar.gz（根目录含 index.html 即可）

# 3.5 启动
cd /data/piflow/znbpzs
docker compose config >/dev/null && echo "compose 校验通过"
docker compose up -d
docker compose ps
docker compose logs --tail 60 app

# 3.6 验证通过后清理压缩包（工具箱目录与运行目录各留一个即可）
rm -f "$DPL"/*.tar.gz
```

首次启动会自动建表，不需要手工迁移。

### 验证

```bash
curl -s -o /dev/null -w 'ui:%{http_code}\n'      http://127.0.0.1:5179/
curl -s -o /dev/null -w 'api:%{http_code}\n'     http://127.0.0.1:5179/api/piflow/v1/
curl -s -o /dev/null -w 'storage:%{http_code}\n' http://127.0.0.1:5179/storage/icon/logo.png
docker compose logs --tail 50 app | grep -E 'Application startup complete|Uvicorn running'
```

浏览器 F12 过滤 404，走一遍「新建对话 → 生成 DAG → 打开画板 → 切历史会话 → 保存」，预期无 404。

### 从旧镜像模式迁移（保留历史数据）

```bash
# 1) 停旧容器（不要 down -v）；旧库镜像必须同为 postgres 15
docker stop piflow-app-znbp piflow-postgres-znbp
docker inspect <旧pg容器> --format '{{.Config.Image}}'

# 2) 搬数据库：数据目录属主是容器内 uid 999，必须 root + 保留数字属主
sudo rsync -aHAX --numeric-ids <旧POSTGRES_DATA>/ /data/piflow/znbpzs/postgres-data/
sudo chown -R 999:999 /data/piflow/znbpzs/postgres-data
sudo chmod 700 /data/piflow/znbpzs/postgres-data

# 3) 其余目录普通用户即可
rsync -a <旧workspace>/ /data/piflow/znbpzs/workspace/
rsync -a <旧storage>/   /data/piflow/znbpzs/storage/
cp -a <旧docker/config>/*.yaml /data/piflow/znbpzs/config/
# 然后从 3.3 继续
```

跨版本或 uid 不一致时改用逻辑备份：旧库 `pg_dump -U piflow -d piflow > /tmp/piflow.sql`，
新库起来后 `docker exec -i piflow-postgres-znbpzs psql -U piflow -d piflow < /tmp/piflow.sql`。
细节见 `docker/deploy/znbpzs/README.md` 第 4 节。

数据搬完后按这个顺序继续（部署套件、代码、前端都不影响已搬好的数据）：

```bash
# 1) 解压部署套件并初始化目录（不会覆盖已有 config/）
mkdir -p /data/piflow/znbpzs-deploy
tar xzf /data/piflow/znbpzs-deploy/piflow-deploy-znbpzs-*.tar.gz -C /data/piflow/znbpzs-deploy
DPL=/data/piflow/znbpzs-deploy
bash "$DPL/bootstrap.sh" /data/piflow/znbpzs

# 2) 关键：旧配置里的数据库地址要改成 compose 服务名 postgres
grep -E '^(host|port|user|password|name):' /data/piflow/znbpzs/config/database.yaml
#    迁移数据目录时 compose 的 POSTGRES_DB/USER/PASSWORD 只在首次初始化生效，
#    必须与旧库一致（以旧 database.yaml 为准），否则 app 连不上

# 3) 放代码与前端（此时容器还没起，脚本会提示用 up -d 启动）
bash "$DPL/update-backend.sh"  "$DPL"/piflow-app-znbpzs-*.tar.gz /data/piflow/znbpzs
bash "$DPL/update-frontend.sh" "$DPL"/piflow-dist-*.tar.gz        /data/piflow/znbpzs

# 4) 启动
cd /data/piflow/znbpzs && docker compose up -d
```

---

## 4. 日常运维（客户机）

> 以下命令默认在 `/data/piflow/znbpzs` 执行，工具箱记为 `DPL=/data/piflow/znbpzs-deploy`。

### 4.1 单独更新后端（代码 / 提示词 / 算子）

```bash
cd /data/piflow/znbpzs
bash "$DPL/update-backend.sh" "$DPL"/piflow-app-znbpzs-*.tar.gz /data/piflow/znbpzs
```

- 自动备份到 `backup/app-<时间>.tar.gz`；
- 覆盖 `app/`，并镜像同步 `workspace/{skills,online,dag_system_node,menu}`（含删除）；
- 自动 `restart app`，末尾打印 40 行日志；
- 不碰 `config/ workspace` 运行数据、`storage`、`logs`、数据库。

### 4.2 单独更新前端

```bash
cd /data/piflow/znbpzs
bash "$DPL/update-frontend.sh" "$DPL"/piflow-dist-*.tar.gz /data/piflow/znbpzs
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
4. **部署脚本与代码包分离**：服务器上的脚本不需要更新；如果改了脚本，重新 `scp` 一次 `docker/deploy/znbpzs` 即可。
5. **`config.example/app.yaml` 里的内网地址**是默认值，换客户要替换，否则相关对接功能不可用（但不影响启动）。
6. **镜像 tag 建议带日期**（如 `20261216`），保留上一版 tag 便于回滚；只改 tag 不必重打镜像。
7. **两套服务同时部署**：容器名、网络名已在 compose 中区分（`piflow-app-znbpzs` / `piflow-znbpzs-net`），端口用 `APP_PORT` 错开（如 5179 / 5177）；必要时用 `docker compose -p piflow-znbpzs up -d` 指定项目名。
8. **阿里云推送失败**：先确认 `docker login` 的账号对 `cnic-piflow` 命名空间有写权限；客户机拉不到镜像时走 2.7 离线 `docker save` / `docker load`。
9. **`.gitignore` 当前忽略了 `vue-web/package-lock.json`**，这是前端 lock 无法入库、构建不可复现的原因；后续建议把该行去掉并提交 lock。
10. **`postgres-data` 属主是容器内 `999:999`**：普通用户 `rm -rf` / `mv` / `rsync` 会 Permission denied，需 `sudo`；迁移拷贝时用 `sudo rsync -aHAX --numeric-ids` 并 `chown -R 999:999`，不要改回登录用户，否则 postgres 报 `data directory has wrong ownership` 反复重启。
11. 其他排障（403/413/图标缺失/容器反复重启）见 `docker/deploy/znbpzs/README.md` 第 8 节。
