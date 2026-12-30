from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class AppConfig(BaseModel):
    app_name: str = "Flow DeepAgent"
    debug: bool = False
    log_level: str = "INFO"
    log_to_console: bool = True
    log_file: str = "app.log"
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 5
    port: int


class WorkspaceDirs(BaseModel):
    artifacts: str = "artifacts"
    outputs: str = "outputs"
    temp: str = "temp"
    logs: str = "logs"


class WorkspaceConfig(BaseModel):
    root: str = "./workspace"
    dirs: WorkspaceDirs = Field(default_factory=WorkspaceDirs)


class CrossDomainNode(BaseModel):
    node_name: str = Field(min_length=1)
    remote_grpc_target: str = Field(min_length=1)
    description: str


class PiFlowEngineConfig(BaseModel):
    sandbox_enabled: bool = False
    local_grpc_target: str = ""


class AgentsConfig(BaseModel):
    prompt_version: str = "v1"
    # 暂不参与 DAG 规划的算子（能力未就绪），由校验层统一拦截。
    excluded_skills: list[str] = ["fork_stop"]


class SourceResolverConfig(BaseModel):
    enabled: bool = False
    llm_tier_enabled: bool = False


class MinIOConfig(BaseModel):
    endpoint: str = ""
    access_key: str = ""
    secret_key: str = ""
    secure: bool = False
    base_prefix: str = "corpus/output/piflow"

class CommunityServerConfig(BaseModel):
    base_url: str = ""


class CrossDagDatasetFilters(BaseModel):
    source: List[str] = Field(default_factory=list)


class CorpusRouteConfig(BaseModel):
    base_url: str = ""
    cross_dag_dataset_filters: CrossDagDatasetFilters = Field(default_factory=CrossDagDatasetFilters)


class RustFSAdminConfig(BaseModel):
    dataset_storage_bootstrap_enabled: bool = False
    base_url: str = ""
    access_key: str = ""
    secret_key: str = ""
    session_token: str = ""
    service: str = "s3"
    region: str = "us-east-1"
    timeout_seconds: int = 30


class JuiceFSConfig(BaseModel):
    endpoint: str = ""
    access_key: str = ""
    secret_key: str = ""
    secure: bool = False
    base_prefix: str = "corpus/output/piflow"


class MCPServer(BaseModel):
    name: str
    url: str
    enabled: bool = True


class MCPRuntimeConfig(BaseModel):
    timeout: int = 10
    retry_interval: int = 5
    health_check_interval: int = 30


class MCPConfig(BaseModel):
    runtime: MCPRuntimeConfig = Field(default_factory=MCPRuntimeConfig)
    servers: List[MCPServer] = Field(default_factory=list)


class ProviderConfig(BaseModel):
    base_url: str
    api_key_env: Optional[str] = None
    parallel_tool_calls: Optional[bool] = True


class LLMConfig(BaseModel):
    provider: str
    model: str
    temperature: float = 0


class PolicyConfig(BaseModel):
    deny_tools: List[str] = Field(default_factory=list)
    allow_tools: List[str] = Field(default_factory=list)
    total_call_budget: int = 100
    per_tool_budget: Dict[str, int] = Field(default_factory=dict)


class DatabaseConfig(BaseModel):
    host: str = "localhost"
    port: int = 5432
    user: str = "postgres"
    password: str = ""
    name: str = "flow_agent"

class DefaultUserConfig(BaseModel):
    name: str
    password: str
    nickname: str


class AuthConfig(BaseModel):
    # 迁移兼容期：禁止停用/注销/重置默认管理员账号
    compat_lock_default_user: bool = True

class MineruConfig(BaseModel):
    api_key: str


class Settings(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    workspace: WorkspaceConfig = Field(default_factory=WorkspaceConfig)
    piflow_engine: PiFlowEngineConfig = Field(default_factory=PiFlowEngineConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    source_resolver: SourceResolverConfig = Field(default_factory=SourceResolverConfig)
    minio: MinIOConfig = Field(default_factory=MinIOConfig)
    juicefs: JuiceFSConfig = Field(default_factory=JuiceFSConfig)
    community_server: CommunityServerConfig = Field(default_factory=CommunityServerConfig)
    corpus_route: CorpusRouteConfig = Field(default_factory=CorpusRouteConfig)
    rustfs_admin: RustFSAdminConfig = Field(default_factory=RustFSAdminConfig)
    llm: LLMConfig = Field(
        default_factory=lambda: LLMConfig(
            provider="dashscope",
            model="qwen-max",
        )
    )
    providers: Dict[str, ProviderConfig] = Field(default_factory=dict)
    mcp: MCPConfig = Field(default_factory=MCPConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    default_user: DefaultUserConfig = Field(default_factory=DefaultUserConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    mineru: MineruConfig = Field(default_factory=MineruConfig)
