import asyncio
import logging
import os
from pathlib import Path

from contextlib import asynccontextmanager

import uvicorn
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from infra.config_loader import get_settings
from infra.logging import init_logging
from runtime.engine import AgentEngine
from runtime.planner_engine import PlannerEngine

from routers.auth_router import router as auth_router
from routers.account_router import router as account_router
from routers.admin_router import router as admin_router
from routers.chat_router import router as chat_router
from routers.community_router import router as community_router
from routers.corpus_router import router as corpus_router
from routers.dataset_router import router as dataset_router
from routers.dag_panel_api import router as dag_router
from routers.dag_runtime_api import router as dag_runtime_router
from routers.data_source_router import router as data_source_router
from routers.storage_router import router as storage_router
from routers.user_router import router as user_router
from routers.workspace_router import router as workspace_router
from routers.workflow_template_router import router as workflow_template_router
from routers.subagent.workflow_advisor.workflow_advisor_router import router as workflow_advisor_router
from routers.schedule_router import router as schedule_router
from chemical import (
    chemical_router,
    get_chemical_service,
    operator_catalog_router,
    property_catalog_router,
    simulation_router,
)
from chemical.process_simulation.simulation_service import (
    initialize_schema as initialize_process_simulation_schema,
    shutdown_run_executor as shutdown_process_simulation_runs,
)
from runtime.schedule.daemon import ScheduleDaemon
from mcp_servers.corpus_mcp import create_mcp_app
from scientific_agents.integration import install_scientific_agents

log = logging.getLogger("flow.api")
PROJECT_ROOT = Path(__file__).resolve().parent
STORAGE_DIR = PROJECT_ROOT / "storage"

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_logging()
    log.info("starting API mode")

    if get_settings().rustfs_admin.dataset_storage_bootstrap_enabled:
        try:
            from services.dataset_storage_bootstrap import initialize_dataset_object_storage

            await asyncio.to_thread(initialize_dataset_object_storage)
        except Exception:
            log.exception("failed to initialize dataset objects in RustFS")

    initialize_process_simulation_schema()
    engine = AgentEngine()
    planner_engine = PlannerEngine()
    await engine.initialize()
    await planner_engine.initialize()
    app.state.engine = engine
    app.state.planner_engine = planner_engine

    try:
        get_chemical_service().recover_stale_running_jobs()
        get_chemical_service().refresh()
    except Exception:
        log.exception("failed to refresh chemical nodes during startup")


    schedule_daemon = ScheduleDaemon()
    app.state.schedule_daemon = schedule_daemon
    schedule_daemon.start()

    log.info("DeepAgent server started")
    try:
        yield
    finally:
        planner_engine = getattr(app.state, "planner_engine", None)
        if planner_engine is not None:
            await planner_engine.shutdown()

        engine = getattr(app.state, "engine", None)
        if engine is not None:
            await engine.shutdown()

        schedule_daemon = getattr(app.state, "schedule_daemon", None)
        if schedule_daemon is not None:
            schedule_daemon.stop()

        shutdown_process_simulation_runs()

app = FastAPI(
    lifespan=lifespan,
    openapi_tags=[
        {"name": "Authentication", "description": "登录与身份认证接口。"},
        {"name": "User Management", "description": "用户注册与账户管理接口。"},
        {"name": "Chat & Sessions", "description": "智能对话、会话及消息管理接口。"},
        {"name": "DAG Tasks", "description": "DAG 任务的创建、查询、更新与删除接口。"},
        {"name": "DAG Design", "description": "DAG 画板定义的保存、读取和格式转换接口。"},
        {"name": "DAG Runtime", "description": "DAG 运行、状态查询、进度查看与停止接口。"},
        {"name": "Skill Management", "description": "技能查询、文件管理、启停及技能包导入导出接口。"},
        {"name": "Workflow Templates", "description": "工作流模板的创建、查询、运行和删除接口。"},
        {"name": "Workflow Advisor", "description": "工作流顾问对话及技能生成状态接口。"},
        {"name": "Community Skills", "description": "社区技能的查询、上传、安装和移除接口。"},
        {"name": "Datasets", "description": "数据集列表、详情、文件和预览接口。"},
        {"name": "Dataset Files", "description": "RustFS 数据集实体文件列表接口。"},
        {"name": "Corpus Connectors", "description": "语料连接器的查询、配置、状态和连通性接口。"},
        {"name": "Corpus Datasets", "description": "语料数据集的查询、详情和文件下载接口。"},
        {"name": "Corpus Storage", "description": "语料对象存储临时凭证与挂载信息接口。"},
        {"name": "Dataspaces & Data Sources", "description": "数据空间、数据源目录及其文件管理接口。"},
        {"name": "Workspace Files", "description": "用户工作区的文件上传、下载、列表和删除接口。"},
        {"name": "Object Storage", "description": "对象存储和 JuiceFS 文件管理接口。"},
        {"name": "Scheduled Jobs", "description": "定时任务及其执行记录的管理接口。"},
        {"name": "Chemical Nodes", "description": "化工计算节点的查询与刷新接口。"},
        {"name": "Chemical Property Catalog", "description": "化工组分、物性方法和物性参数校验接口。"},
        {"name": "Chemical Process Simulation", "description": "化工流程模拟草稿、运行及可用单元操作接口。"},
    ],
)

# 新建父路由，统一加 /api 前缀
api_router = APIRouter(prefix="/api/piflow/v1")

api_router.include_router(auth_router)
api_router.include_router(chat_router)
api_router.include_router(community_router)
api_router.include_router(corpus_router)
api_router.include_router(dataset_router)
api_router.include_router(dag_router)
api_router.include_router(dag_runtime_router)
api_router.include_router(data_source_router)
api_router.include_router(storage_router)
api_router.include_router(user_router)
api_router.include_router(account_router)
api_router.include_router(admin_router)
api_router.include_router(workspace_router)
api_router.include_router(workflow_template_router)
api_router.include_router(workflow_advisor_router)
api_router.include_router(schedule_router)
api_router.include_router(chemical_router)
api_router.include_router(property_catalog_router)
api_router.include_router(operator_catalog_router)
api_router.include_router(simulation_router)

# 把父router挂载到app
app.include_router(api_router)

# Expose the in-process corpus MCP server through the host API. The scientific
# dataset agent can use the same app locally, while external MCP clients use
# this Streamable HTTP endpoint.
app.mount("/api/piflow/v1/mcp", create_mcp_app())

# Register the migrated scientific agents in this host application. This adds
# forecast routes and the unified agent/session API, and starts dataset QA in
# the host lifespan so it can use the MCP endpoint above.
install_scientific_agents(app)

STORAGE_DIR.mkdir(parents=True, exist_ok=True)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/storage", StaticFiles(directory=STORAGE_DIR), name="storage")

if __name__ == "__main__":
    init_logging()
    settings = get_settings()
    enable_reload = os.getenv("FLOW_API_RELOAD", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    port = settings.app.port

    if enable_reload:
        log.info("starting uvicorn with reload enabled on port %s", port)
        uvicorn.run(
            "server:app",
            host="0.0.0.0",
            port=port,
            reload=True,
        )
    else:
        log.info("starting uvicorn without reload on port %s", port)
        uvicorn.run(
            app,
            host="0.0.0.0",
            port=port,
            reload=False,
        )
