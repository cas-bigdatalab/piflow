-- 适用场景：旧版本数据库升级到新版本时，化学节点相关表结构落后（如缺 software_key 列），
--           服务启动报 "column \"software_key\" of relation ... does not exist"。
--           仅在「旧库迁移到新版本」时执行一次；全新部署不需要（首次启动自动建表）。
-- 安全性：只删化学节点相关的三张缓存表，不涉及会话/任务/数据集；启动后按 config 重新同步。
--         使用 IF EXISTS，可重复执行；误执行也只是让化学节点缓存重建一次。
-- 执行顺序：先停 app → 执行本脚本 → 启动 app（由服务启动逻辑 CREATE TABLE IF NOT EXISTS 重建）。
-- 库名以 config/database.yaml 的 name 为准（两套外部署默认 piflow，勿照抄化工环境的 mydb-chemdc）。
--
-- 用法（库名/容器名按实际服务替换，zdhlsxbp 对应 piflow-postgres-zdhlsxbp）：
--   docker compose stop app
--   docker exec -i piflow-postgres-znbpzs psql -U piflow -d piflow < drop_chemical_tables.sql
--   docker compose up -d app

BEGIN;

DROP TABLE IF EXISTS chemical_node_running_jobs;
DROP TABLE IF EXISTS chemical_node_software_instances;
DROP TABLE IF EXISTS chemical_nodes;

COMMIT;
