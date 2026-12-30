from pathlib import Path

import yaml

from infra.settings import (
    CommunityServerConfig,
    CorpusRouteConfig,
    CrossDomainNode,
    DatabaseConfig,
    PolicyConfig,
    RustFSAdminConfig,
    Settings,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = PROJECT_ROOT / "config"


def load_yaml(path: Path):
    if not path.exists():
        return {}

    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_settings() -> Settings:
    app_config = load_yaml(CONFIG_DIR / "app.yaml")
    llm_config = load_yaml(CONFIG_DIR / "llm.yaml")
    mcp_config = load_yaml(CONFIG_DIR / "mcp_servers.yaml")
    policy_config = load_yaml(CONFIG_DIR / "policy.yaml")
    database_config = load_yaml(CONFIG_DIR / "database.yaml")
    default_user_config = load_yaml(CONFIG_DIR / "default_user.yaml")
    workspace_config = app_config.get("workspace", {})
    piflow_engine_config = app_config.get("piflow_engine", {})
    minio_config = app_config.get("minio", {})
    juicefs_config = app_config.get("juicefs", {})
    mineru_config = load_yaml(CONFIG_DIR / "mineru.yaml")

    community_server_config = app_config.get("community_server", {})
    corpus_route_config = app_config.get("corpus_route", {})
    rustfs_admin_config = app_config.get("rustfs_admin", {})

    config = {
        **app_config,
        **llm_config,
        "workspace": workspace_config,
        "piflow_engine": piflow_engine_config,
        "minio": minio_config,
        "juicefs": juicefs_config,
        "community_server": CommunityServerConfig(**community_server_config),
        "corpus_route": CorpusRouteConfig(**corpus_route_config),
        "rustfs_admin": RustFSAdminConfig(**rustfs_admin_config),
        "mcp": mcp_config,
        **default_user_config,
        "policy": PolicyConfig(**policy_config.get("policy", {})),
        "database": DatabaseConfig(**database_config),
        "mineru": mineru_config,
    }

    return Settings(**config)


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings

    if _settings is None:
        _settings = load_settings()

    return _settings


def get_cross_domain_nodes() -> list[CrossDomainNode]:
    config = load_yaml(CONFIG_DIR / "cross_domain_nodes.yaml")
    return [CrossDomainNode(**node) for node in config.get("nodes", [])]


def get_local_piflow_target() -> str:
    """Cross-domain submissions must stay on the engine sharing the platform DB."""
    target = get_settings().piflow_engine.local_grpc_target.strip()
    if not target:
        raise RuntimeError("Cross-domain submission requires piflow_engine.local_grpc_target in config/app.yaml")
    return target


def resolve_workspace_root(root: str | Path | None = None) -> Path:
    raw_root = Path(root if root is not None else get_settings().workspace.root)
    if raw_root.is_absolute():
        return raw_root.resolve()
    return (PROJECT_ROOT / raw_root).resolve()
