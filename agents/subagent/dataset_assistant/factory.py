"""Dataset Assistant subagent factory。

独立于主 AgentFactory 实现：
- tools 只挂载 dataset_search / dataset_preview（不挂 exec_shell，保持只读语义）
- 不注册进全局 registry，不影响主 agent 工具列表
- 不加载 skills 目录（数据集检索不依赖 SKILL.md）
"""
import os

from deepagents import create_deep_agent
from deepagents.backends.filesystem import FilesystemBackend
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver

from infra.config_loader import get_settings
from runtime.workspace_manager import WorkspaceManager
from tools.dataset_tools import dataset_preview, dataset_search

from .prompt import build_dataset_assistant_system_prompt


def build_transient_thread_id(prefix: str = "tmp") -> str:
    import uuid
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class DatasetAssistantAgentFactory:
    @staticmethod
    def create_agent(
        *,
        system_prompt_override: str | None = None,
        context_text: str | None = None,
    ):
        settings = get_settings()

        llm_cfg = settings.llm
        provider_name = llm_cfg.provider
        provider_cfg = settings.providers.get(provider_name)

        if provider_cfg is None:
            raise ValueError(f"Provider config not found: {provider_name}")

        api_key = None
        if provider_cfg.api_key_env:
            api_key = os.getenv(provider_cfg.api_key_env)
        if not api_key:
            api_key = os.getenv("LLM_API_KEY")
        if not api_key:
            raise ValueError(
                f"Missing API key for provider '{provider_name}'. "
                f"Set {provider_cfg.api_key_env} or LLM_API_KEY."
            )

        llm = ChatOpenAI(
            model=llm_cfg.model,
            temperature=llm_cfg.temperature,
            api_key=api_key,
            base_url=provider_cfg.base_url,
            max_retries=5,
        )

        base_prompt = (system_prompt_override or build_dataset_assistant_system_prompt()).strip()
        system_prompt = (
            f"{base_prompt}\n\n{context_text.strip()}" if context_text else base_prompt
        )

        workspace = WorkspaceManager()
        workspace.ensure_workspace()

        backend = FilesystemBackend(
            root_dir=workspace.get_root(),
            virtual_mode=True,
        )

        return create_deep_agent(
            model=llm,
            tools=[dataset_search, dataset_preview],
            system_prompt=system_prompt,
            backend=backend,
            checkpointer=MemorySaver(),
            debug=False,
        )
