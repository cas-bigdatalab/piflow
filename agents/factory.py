import hashlib
import logging
import os

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StoreBackend, StateBackend
from langchain_openai import ChatOpenAI
import agents.factory as factory_module

from tools import ToolSpec
from tools.core.registry import registry
from infra.config_loader import get_settings
from infra.non_thinking import non_thinking_options
from .prompts import build_system_prompt as _build_system_prompt_v2
from .prompts_v1 import build_system_prompt as _build_system_prompt_v1
from .middleware import install_registry_hooks

from runtime.workspace_manager import WorkspaceManager
from deepagents.backends.filesystem import FilesystemBackend
from agents.subagent.skill_creator.factory import override_factory_prompt
from agents.subagent.skill_creator.prompt import build_skill_creator_route_prompt_block
from agents.subagent.dataset_assistant.prompt import build_dataset_assistant_route_prompt_block

from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from .tools import exec_shell

log = logging.getLogger(__name__)


def build_system_prompt(skills=None, extra_sections: list[str] | None = None) -> str:
    """按配置选择 planner prompt 版本。

    保留模块级函数名，以兼容 skill_creator 通过 override_factory_prompt
    对本函数的临时替换。
    """
    version = (get_settings().agents.prompt_version or "v1").strip().lower()
    builder = _build_system_prompt_v1 if version == "v1" else _build_system_prompt_v2
    return builder(skills=skills, extra_sections=extra_sections)


class AgentFactory:
    @staticmethod
    def _ensure_builtin_tools_registered() -> None:
        if registry.has("shell.exec_shell"):
            return

        spec = ToolSpec(
            name="shell.exec_shell",
            description="执行终端命令",
            func=exec_shell,
            args_schema=exec_shell.args_schema
        )
        registry.register(spec, exec_shell)

    # 生成 tool 能力描述
    @staticmethod
    def build_tool_prompt():

        records = registry.list_records()

        if not records:
            return "当前系统未注册任何工具。"

        lines = []

        for rec in records:

            spec = rec.spec

            # 工具名 + 描述
            lines.append(
                f"- {spec.name}: {spec.description}"
            )

        return "\n".join(lines)

    @staticmethod
    def create_agent():

        settings = get_settings()

        llm_cfg = settings.llm
        provider_name = llm_cfg.provider

        provider_cfg = settings.providers.get(provider_name)

        if provider_cfg is None:
            raise ValueError(f"Provider config not found: {provider_name}")

        # -----------------------------
        # 读取 API Key
        # -----------------------------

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

        # -----------------------------
        # 创建 LLM
        # -----------------------------

        model_kwargs = {}
        if provider_cfg.parallel_tool_calls is not None:
            model_kwargs["parallel_tool_calls"] = provider_cfg.parallel_tool_calls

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
            model_kwargs=model_kwargs,
            **non_thinking,
        )

        # -----------------------------
        # 加载工具
        # -----------------------------

        AgentFactory._ensure_builtin_tools_registered()

        tools = [
            exec_shell
        ]

        install_registry_hooks(registry)

        # 构建工具能力说明
        tool_prompt = AgentFactory.build_tool_prompt()

        # 把工具能力注入 system prompt
        prompt_version = (settings.agents.prompt_version or "v1").strip().lower()
        prompt_sections = [
            build_skill_creator_route_prompt_block(),
            build_dataset_assistant_route_prompt_block(),
        ]

        system_prompt = build_system_prompt(extra_sections=prompt_sections)

        log.info(
            "planner prompt prepared version=%s length=%s hash=%s",
            prompt_version,
            len(system_prompt),
            hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12],
        )

        # -----------------------------
        # 创建 DeepAgent
        # -----------------------------

        workspace = WorkspaceManager()
        workspace.ensure_workspace()

        #创建带有长期记忆的综合性backend
        # backend = FilesystemBackend(
        #     root_dir=workspace.get_root(),
        #     virtual_mode=True
        # )

        store = InMemoryStore()

        # def make_backend(runtime):
        #     return CompositeBackend(
        #         default=FilesystemBackend(
        #             root_dir=workspace.get_root(),
        #             virtual_mode=True
        #         ),
        #         routes={
        #             "/memories/": StoreBackend(
        #                             runtime,
        #                             namespace=lambda ctx: (
        #                                 ctx.runtime.context.user_id,
        #                             )
        #                         )
        #         }
        #     )

        backend = CompositeBackend(
            default=FilesystemBackend(
                root_dir=workspace.get_root(),
                virtual_mode=True
            ),
            routes={
                "/memories/": StoreBackend(
                    namespace=lambda ctx: (
                        ((getattr(getattr(ctx, "runtime", None), "context", None) or {}).get("user_id", "default_user")),
                    )
                )
            }
        )

        memory = MemorySaver()

        agent = create_deep_agent(
            model=llm,
            tools=tools,
            system_prompt=system_prompt,
            # backend=make_backend,
            backend=backend,
            store = store,
            checkpointer=memory,
            skills = ["/skills/", "/skills/generated/", "/dag_system_node/"],
            interrupt_on = {
                "write_file": False,
                "read_file": False,
                "edit_file": False,
            },
            debug = False,
        )

        return agent
