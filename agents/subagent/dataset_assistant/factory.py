"""Dataset Assistant subagent factory。

独立于主 AgentFactory 实现：
- 数据集工具通过进程内 ``corpus_mcp`` 挂载（search / directory / resolve / preview）；
- 数据源工具通过专属的进程内 ``dataspace_mcp`` 挂载（列表 / 详情 / 目录），
  该服务不对外暴露，scientific agent 的工具清单不受影响；
- 不注册进全局 registry，不影响主 agent 工具列表；
- 不加载 skills 目录（数据集检索不依赖 SKILL.md）。
"""
import asyncio
import logging
import os
from typing import Any

from deepagents import create_deep_agent
from deepagents.backends.filesystem import FilesystemBackend
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver

from infra.config_loader import get_settings
from infra.non_thinking import non_thinking_options
from runtime.workspace_manager import WorkspaceManager
from tools.corpus_dataset_tools import build_corpus_dataset_tools
from tools.dataspace_source_tools import build_dataspace_tools

from .prompt import build_dataset_assistant_system_prompt

log = logging.getLogger("flow.dataset_assistant")


def build_transient_thread_id(prefix: str = "tmp") -> str:
    import uuid
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class DatasetAssistantAgentFactory:
    @staticmethod
    async def build_tools() -> list[Any]:
        """按 MCP Server 的真实定义构建工具；不可用时降级为空列表。"""
        try:
            corpus_tools = await build_corpus_dataset_tools()
        except Exception:
            log.exception("dataset assistant corpus mcp tools unavailable")
            return []

        try:
            dataspace_tools = await build_dataspace_tools()
        except Exception:
            log.exception("dataset assistant dataspace mcp tools unavailable")
            dataspace_tools = []

        tools = [*corpus_tools, *dataspace_tools]
        if not tools:
            log.warning("dataset assistant has no available mcp tools")
        return tools

    @staticmethod
    def _create_agent(
        *,
        tools: list[Any],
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

        non_thinking = non_thinking_options(
            provider=provider_name,
            model=llm_cfg.model,
            base_url=provider_cfg.base_url,
        )

        llm = ChatOpenAI(
            model=llm_cfg.model,
            temperature=llm_cfg.temperature,
            api_key=api_key,
            base_url=provider_cfg.base_url,
            max_retries=5,
            **non_thinking,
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
            tools=tools,
            system_prompt=system_prompt,
            backend=backend,
            checkpointer=MemorySaver(),
            debug=False,
        )

    @classmethod
    async def create_agent_async(
        cls,
        *,
        system_prompt_override: str | None = None,
        context_text: str | None = None,
        tools: list[Any] | None = None,
    ):
        """异步构建 subagent（MCP 工具需要事件循环，引擎初始化与运行时都用这个入口）。"""
        resolved_tools = tools if tools is not None else await cls.build_tools()
        return cls._create_agent(
            tools=resolved_tools,
            system_prompt_override=system_prompt_override,
            context_text=context_text,
        )

    @classmethod
    def create_agent(
        cls,
        *,
        system_prompt_override: str | None = None,
        context_text: str | None = None,
        tools: list[Any] | None = None,
    ):
        """同步兼容入口：仅在没有运行中事件循环时使用。"""
        if tools is None:
            try:
                tools = asyncio.run(cls.build_tools())
            except RuntimeError:
                log.warning(
                    "create_agent called inside a running loop; use create_agent_async instead"
                )
                tools = []
        return cls._create_agent(
            tools=tools,
            system_prompt_override=system_prompt_override,
            context_text=context_text,
        )
