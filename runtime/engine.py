import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from agents.factory import AgentFactory
from agents.skill_planner.factory import SkillPlannerAgentFactory
from agents.subagent.skill_creator.factory import SkillCreatorAgentFactory
from agents.subagent.skill_creator.prompt import is_skill_creator_route_marker, strip_route_marker
from agents.subagent.dataset_assistant.factory import DatasetAssistantAgentFactory
from agents.subagent.dataset_assistant.prompt import (
    is_dataset_assistant_route_marker,
    strip_dataset_route_marker,
)
from agents.subagent.workflow_advisor.factory import AdvisorAgentFactory
from infra.config_loader import get_settings
from infra.env_loader import load_dotenv_file
from infra.logging import init_logging
from database.user_schema import init_auth_db, seed_auth_roles
from mcp_runtime.mcp_runtime import MCPRuntime
from runtime.chat_store import ensure_thread_access, save_message, save_message_payload, update_thread_time, init_db, \
    get_content_messages, get_chat_files_by_message
from runtime.dag_manager import init_dag_db
from runtime.dag_validation import (
    build_pipeline_correction_message,
    merge_pipeline_answer,
    strip_undeclared_params,
    validate_pipeline_answer,
)
from runtime.piflow_adapter import init_piflow_run_tracking_db
from runtime.schedule.repository import init_schedule_tables
from runtime.skill_manage import init_dag_skills_to_database
from runtime.dataset_manager import init_dataset_table
from runtime.workflow_template_manager import init_workflow_template_db
from runtime.workspace_manager import WorkspaceManager
from runtime.events import (
    emit_subagent_finished,
    emit_subagent_progress as emit_subagent_progress_event,
    emit_subagent_started,
)
from services.dag_panel_service import get_skill_info_by_id
from services.subagent.skill_creator.handoff import (
    build_skill_creator_handoff_message,
    coerce_subagent_event_to_agent_event,
    is_skill_creator_route_prefix,
    resolve_handoff_final_answer,
)
from services.subagent.skill_creator.service import SKILL_CREATOR_TASK, SkillCreatorService
from services.subagent.dataset_assistant.handoff import (
    DATASET_ASSISTANT_ROUTE_MARKER,
    build_dataset_assistant_handoff_message,
    build_dataset_preview_reply,
    is_dataset_assistant_route_prefix,
    resolve_dataset_handoff_final_answer,
    should_pre_route_dataset_intent,
)
from services.subagent.dataset_assistant.service import (
    DATASET_ASSISTANT_TASK,
    DatasetAssistantService,
)
from services.subagent.workflow_advisor.advisor_service import WorkflowAdvisorService
from services.user_service import init_default_user
from tools.core.registry import registry
from tools.corpus_dataset_tools import close_corpus_mcp_client
from tools.dataspace_source_tools import close_dataspace_mcp_client

log = logging.getLogger("flow.piflow_engine")


def _preview_text(value: Any, limit: int = 120) -> str:
    if value is None:
        return ""

    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def _message_content_text(content: Any) -> str:
    if content is None:
        return ""

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text") or item.get("content") or item.get("input")
                if text:
                    parts.append(str(text))
            elif item is not None:
                parts.append(str(item))
        return "".join(parts)

    if isinstance(content, dict):
        text = content.get("text") or content.get("content") or content.get("input")
        if text:
            return str(text)

    return str(content)


def _message_content_preview(content: Any) -> str:
    return _preview_text(_message_content_text(content))


def _is_pipeline_payload(parsed: Any) -> bool:
    if not isinstance(parsed, dict):
        return False

    task = parsed.get("task")
    top_level_nodes = parsed.get("nodes")

    if isinstance(task, dict):
        if isinstance(top_level_nodes, list) and len(top_level_nodes) > 0:
            return True
        if isinstance(task.get("nodes"), list) and len(task.get("nodes")) > 0:
            return True
        if isinstance(parsed.get("steps"), list) and len(parsed.get("steps")) > 0:
            return True
        if isinstance(task.get("steps"), list) and len(task.get("steps")) > 0:
            return True

    return isinstance(top_level_nodes, list) and len(top_level_nodes) > 0


def _try_extract_pipeline_json_object(text: str) -> str | None:
    for start, ch in enumerate(text):
        if ch != "{":
            continue

        depth = 0
        in_string = False
        escaped = False

        for end in range(start, len(text)):
            current = text[end]
            if in_string:
                if escaped:
                    escaped = False
                elif current == "\\":
                    escaped = True
                elif current == '"':
                    in_string = False
                continue

            if current == '"':
                in_string = True
                continue

            if current == "{":
                depth += 1
            elif current == "}":
                depth -= 1
                if depth == 0:
                    candidate = text[start : end + 1].strip()
                    try:
                        parsed = json.loads(candidate)
                    except Exception:
                        break
                    if _is_pipeline_payload(parsed):
                        return candidate
                    break
    return None


def _normalize_pipeline_answer_for_ui(text: str) -> str:
    content = str(text or "").strip()
    if not content:
        return content

    try:
        parsed = json.loads(content)
    except Exception:
        parsed = None

    if _is_pipeline_payload(parsed):
        return content

    if "```" in content:
        return content

    pipeline_json = _try_extract_pipeline_json_object(content)
    if not pipeline_json:
        return content

    prefix, suffix = content.split(pipeline_json, 1)
    prefix = prefix.strip()
    suffix = suffix.strip()
    fenced = f"```json\n{pipeline_json}\n```"
    return "\n\n".join(part for part in [prefix, fenced, suffix] if part)


def _strip_all_route_markers(text: str) -> str:
    return strip_dataset_route_marker(strip_route_marker(text))


def _normalized_stream_delta(previous_text: str, current_text: str) -> tuple[str, str]:
    previous_visible = _strip_all_route_markers(_normalize_pipeline_answer_for_ui(previous_text))
    current_visible = _strip_all_route_markers(_normalize_pipeline_answer_for_ui(current_text))

    if current_visible.startswith(previous_visible):
        return current_visible[len(previous_visible):], current_visible

    return current_visible, current_visible


def _normalize_attachment_records(
    attachments: list[Any] | None,
    user_id: str,
    workspace: WorkspaceManager,
) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    for item in attachments or []:
        if isinstance(item, str):
            path = item.strip()
            if not path:
                continue
            try:
                normalized.append({
                    "path": workspace.to_user_relative_path(user_id, path),
                    "name": Path(path).name or path,
                    "type_code": "local",
                    "source_id": "",
                })
            except ValueError:
                continue
            continue

        if not isinstance(item, dict):
            continue

        path = str(item.get("path") or item.get("virtual_path") or "").strip()
        if not path:
            continue
        type_code = str(item.get("type_code") or "local").strip().lower() or "local"
        source_id = str(item.get("source_id") or "").strip()
        name = str(item.get("name") or item.get("original_filename") or "").strip()

        if type_code == "dataspace":
            normalized.append({
                "path": path.strip("/"),
                "name": name or Path(path).name or path,
                "type_code": "dataspace",
                "source_id": source_id,
            })
            continue

        try:
            relative_path = workspace.to_user_relative_path(user_id, path)
        except ValueError:
            continue
        normalized.append({
            "path": relative_path,
            "name": name or Path(relative_path).name or relative_path,
            "type_code": "local",
            "source_id": "",
        })

    return normalized


def _build_attachment_context(
    attachments: list[Any] | None,
    user_id: str,
    workspace: WorkspaceManager,
) -> str:
    normalized = _normalize_attachment_records(attachments, user_id, workspace)
    if not normalized:
        return ""

    lines = [
        "本次请求上传的文件：",
        "优先将这些文件作为当前任务的主要输入。",
        "除非用户请求确实存在歧义，否则不要扫描整个 workspace，也不要追问该使用哪个文件。",
        "如果附件形如 dataspace://<source_id>/<relative_path>，则必须将其视为 Dataspace 文件，并生成 dataspace_file_source_stop。",
        "对 dataspace://<source_id>/<relative_path>，必须保留 source_id 与 relative_path，映射到 Dataspace 输入节点参数，禁止改写为 source_stop.file_path。",
    ]
    for item in normalized:
        if item["type_code"] == "dataspace":
            lines.append(
                f'- dataspace://{item["source_id"]}/{item["path"]} '
                f'(type_code=dataspace, name={item["name"]})'
            )
        else:
            lines.append(
                f'- {workspace.to_user_virtual_path(user_id, item["path"])} '
                f'(type_code=local, name={item["name"]})'
            )
    if len(normalized) == 1:
        only = normalized[0]
        default_ref = (
            f'dataspace://{only["source_id"]}/{only["path"]}'
            if only["type_code"] == "dataspace"
            else workspace.to_user_virtual_path(user_id, only["path"])
        )
        lines.append(f'如果用户说“这个文件”“那个文件”或“上传的文件”，默认指向：{default_ref}')
    else:
        lines.append("如果用户提到某个上传文件，先从上面的列表中解析，再决定是否需要追问。")
    return "\n".join(lines)


def _build_input_source_facts(message: str, request_id: str) -> str:
    """按开关注入输入源事实块；任何异常都降级为不注入。"""
    try:
        if not getattr(get_settings().source_resolver, "enabled", False):
            return ""
    except Exception:
        return ""

    try:
        from agents.input_source_prompt import render_input_source_facts
        from services.source_resolver.context import extract_confirmed_sources, extract_dag_json
        from services.source_resolver.service import resolve_sources

        dag_json = extract_dag_json(message)
        known_sources = extract_confirmed_sources(dag_json) if dag_json else []
        manifest = resolve_sources(message, known_sources=known_sources)
        facts = render_input_source_facts(manifest)
        if facts:
            log.info(
                "input source facts injected request_id=%s status=%s trigger=%s items=%s",
                request_id,
                manifest.status,
                manifest.trace.get("trigger"),
                len(manifest.items),
            )
        return facts
    except Exception:
        log.exception("input source resolver failed request_id=%s", request_id)
        return ""


def _append_reasoning_part(parts: list[str], seen: set[str], value: Any) -> None:
    text = _message_content_text(value).strip()
    if not text or text in seen:
        return
    seen.add(text)
    parts.append(text)


def _extract_reasoning_text(message: Any) -> str:
    parts: list[str] = []
    seen: set[str] = set()

    additional_kwargs = getattr(message, "additional_kwargs", None) or {}
    reasoning = additional_kwargs.get("reasoning")

    if isinstance(reasoning, str):
        _append_reasoning_part(parts, seen, reasoning)
    elif isinstance(reasoning, dict):
        _append_reasoning_part(parts, seen, reasoning.get("reasoning") or reasoning.get("text"))
        for item in reasoning.get("summary") or []:
            if isinstance(item, dict):
                _append_reasoning_part(parts, seen, item.get("text") or item.get("reasoning"))
            else:
                _append_reasoning_part(parts, seen, item)
    elif isinstance(reasoning, list):
        for item in reasoning:
            if isinstance(item, dict):
                _append_reasoning_part(parts, seen, item.get("reasoning") or item.get("text"))
                for summary_item in item.get("summary") or []:
                    if isinstance(summary_item, dict):
                        _append_reasoning_part(
                            parts,
                            seen,
                            summary_item.get("text") or summary_item.get("reasoning"),
                        )
                    else:
                        _append_reasoning_part(parts, seen, summary_item)
            else:
                _append_reasoning_part(parts, seen, item)

    content = getattr(message, "content", None)
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "reasoning":
                continue
            _append_reasoning_part(parts, seen, block.get("reasoning") or block.get("text"))
            for item in block.get("summary") or []:
                if isinstance(item, dict):
                    _append_reasoning_part(parts, seen, item.get("text") or item.get("reasoning"))
                else:
                    _append_reasoning_part(parts, seen, item)

    return "\n".join(parts).strip()


def _is_ai_message(message: Any) -> bool:
    message_type = str(getattr(message, "type", message.__class__.__name__)).lower()
    return "ai" in message_type


def _extract_ai_message_from_event(event: Any) -> tuple[str, dict[str, Any] | None]:
    if not isinstance(event, dict):
        return "", None

    for payload in event.values():
        if not isinstance(payload, dict):
            continue

        messages = payload.get("messages")
        if not isinstance(messages, list):
            continue

        for message in reversed(messages):
            if not _is_ai_message(message):
                continue

            tool_calls = getattr(message, "tool_calls", None)
            if tool_calls:
                continue

            text = _message_content_text(getattr(message, "content", ""))
            metadata = getattr(message, "response_metadata", None)
            token_usage = metadata.get("token_usage") if metadata else None
            return text, token_usage

    return "", None


def _extract_final_response(events: list[Any]) -> tuple[str, dict[str, Any] | None]:
    for event in reversed(events):
        text, token_usage = _extract_ai_message_from_event(event)
        if text or token_usage:
            return text, token_usage
    return "", None


def _extract_reasoning_from_event(event: Any) -> str:
    if not isinstance(event, dict):
        return ""

    parts: list[str] = []
    seen: set[str] = set()

    for payload in event.values():
        if not isinstance(payload, dict):
            continue

        messages = payload.get("messages")
        if not isinstance(messages, list):
            continue

        for message in messages:
            if not _is_ai_message(message):
                continue
            _append_reasoning_part(parts, seen, _extract_reasoning_text(message))

    return "\n".join(parts).strip()


def _split_stream_part(stream_part: Any) -> tuple[str | None, Any]:
    if not isinstance(stream_part, tuple):
        return None, stream_part

    if len(stream_part) == 2:
        mode, data = stream_part
        return str(mode), data

    if len(stream_part) == 3:
        _, mode, data = stream_part
        return str(mode), data

    return None, stream_part


def _merge_text_delta(current_text: str, incoming_text: str) -> tuple[str, str]:
    if not incoming_text:
        return "", current_text

    if incoming_text.startswith(current_text):
        delta = incoming_text[len(current_text):]
        return delta, incoming_text

    return incoming_text, current_text + incoming_text


def _summarize_event(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {
            "nodes": ["unknown"],
            "message_types": [],
            "tool_calls": [],
            "preview": _preview_text(event),
        }

    nodes: list[str] = []
    message_types: list[str] = []
    tool_calls: list[str] = []
    preview = ""

    for node_name, payload in event.items():
        nodes.append(str(node_name))

        if not isinstance(payload, dict):
            if not preview:
                preview = _preview_text(payload)
            continue

        messages = payload.get("messages")
        if not isinstance(messages, list):
            continue

        for message in messages:
            message_type = getattr(message, "type", None) or message.__class__.__name__
            message_types.append(str(message_type))

            for tool_call in getattr(message, "tool_calls", None) or []:
                if isinstance(tool_call, dict):
                    name = tool_call.get("name") or tool_call.get("id")
                else:
                    name = getattr(tool_call, "name", None) or getattr(tool_call, "id", None)

                if name:
                    tool_calls.append(str(name))

            if not preview and _is_ai_message(message) and not getattr(message, "tool_calls", None):
                preview = _message_content_preview(getattr(message, "content", ""))

    return {
        "nodes": nodes,
        "message_types": message_types,
        "tool_calls": tool_calls,
        "preview": preview,
    }


def _copy_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    copied: list[dict[str, Any]] = []
    for item in messages:
        message: dict[str, Any] = {
            "role": item.get("role", ""),
            "content": item.get("content", ""),
        }
        # 保留消息 id，让 LangGraph 的 add_messages 按 id 覆盖而不是重复追加
        if item.get("id"):
            message["id"] = item["id"]
        copied.append(message)
    return copied


async def _iter_agent_stream(
    agent: Any,
    input_message: dict[str, Any],
    config: dict[str, Any],
    *,
    skip: bool = False,
    stream_mode: Any = None,
):
    """代理 agent.astream，skip=True 时不产生任何事件（用于确定性预路由）。"""
    if skip:
        return

    kwargs: dict[str, Any] = {"config": config}
    if stream_mode is not None:
        kwargs["stream_mode"] = stream_mode

    async for stream_part in agent.astream(input_message, **kwargs):
        yield stream_part


class AgentEngine:

    def __init__(self, agent=None):
        self.agent = agent
        self.initialized = False
        self.settings = get_settings()
        self.mcp_runtime = MCPRuntime(self.settings.mcp)
        self.skill_creator_agent = None
        self.skill_creator_service = None
        self.dataset_assistant_agent = None
        self.dataset_assistant_service = None
        self.workflow_advisor_agent = None
        self.workflow_advisor_service = None


    async def initialize(self):
        if self.initialized:
            return

        init_logging()
        log.info("initializing Agent Runtime")

        load_dotenv_file()
        log.info("loading env files complete")

        init_db()
        init_dag_db()
        init_auth_db()
        init_piflow_run_tracking_db()
        init_dag_skills_to_database()
        init_default_user()
        seed_auth_roles()
        init_workflow_template_db()
        init_schedule_tables()
        init_dataset_table()
        log.info("initializing database complete")

        self.agent = AgentFactory.create_agent()
        # planner agent
        # self.agent = SkillPlannerAgentFactory.create_agent()

        self.skill_creator_agent = SkillCreatorAgentFactory.create_agent()
        self.skill_creator_service = SkillCreatorService(
            skill_creator_agent=self.skill_creator_agent,
            emit_subagent_progress=self.emit_subagent_progress,
            spawn_background_subagent=self.spawn_background_subagent,
            log_stream_event=self._log_stream_event,
            split_stream_part=_split_stream_part,
            is_ai_message=_is_ai_message,
            extract_reasoning_text=_extract_reasoning_text,
            merge_text_delta=_merge_text_delta,
            message_content_text=_message_content_text,
            extract_reasoning_from_event=_extract_reasoning_from_event,
            extract_final_response=_extract_final_response,
            preview_text=_preview_text,
        )

        self.dataset_assistant_agent = await DatasetAssistantAgentFactory.create_agent_async()
        self.dataset_assistant_service = DatasetAssistantService(
            dataset_assistant_agent=self.dataset_assistant_agent,
            emit_subagent_progress=self.emit_subagent_progress,
            spawn_background_subagent=self.spawn_background_subagent,
            log_stream_event=self._log_stream_event,
            split_stream_part=_split_stream_part,
            is_ai_message=_is_ai_message,
            extract_reasoning_text=_extract_reasoning_text,
            merge_text_delta=_merge_text_delta,
            message_content_text=_message_content_text,
            extract_reasoning_from_event=_extract_reasoning_from_event,
            extract_final_response=_extract_final_response,
            preview_text=_preview_text,
        )

        # 初始化 WorkflowAdvisorAgent
        self.workflow_advisor_agent = AdvisorAgentFactory.create_agent()

        self.workflow_advisor_service = WorkflowAdvisorService(
            advisor_agent=self.workflow_advisor_agent,
            skill_resolver=get_skill_info_by_id,
        )

        self.initialized = True
        log.info("Agent Runtime initialized")

    def _prepare_request(
        self,
        message: str,
        thread_id: str,
        user_id: str,
        request_id: str,
        attachments: list[Any] | None = None,
        message_id: int | None = None,
    ) -> tuple[dict[str, Any], WorkspaceManager, list[str]]:
        registry.begin_request()

        log.info(
            "request started request_id=%s thread_id=%s user_id=%s input_chars=%s preview=%s",
            request_id,
            thread_id,
            user_id,
            len(message),
            _preview_text(message),
        )

        # history = get_messages(thread_id)
        history = get_content_messages(thread_id)
        log.info(
            "history loaded request_id=%s thread_id=%s message_count=%s",
            request_id,
            thread_id,
            len(history),
        )

        if not ensure_thread_access(user_id, thread_id, message[:30]):
            raise ValueError("thread not found or access denied")

        update_thread_time(thread_id)

        workspace = WorkspaceManager()
        resolved_attachments: list[Any] = list(attachments or [])
        if message_id is not None:
            resolved_attachments.extend(get_chat_files_by_message(thread_id, str(message_id)))

        normalized_attachments = _normalize_attachment_records(resolved_attachments, user_id, workspace)
        attachment_context = _build_attachment_context(normalized_attachments, user_id, workspace)
        input_content = message
        if attachment_context:
            input_content = f"{message}\n\n{attachment_context}"
            log.info(
                "attachments injected request_id=%s thread_id=%s attachment_count=%s attachments=%s",
                request_id,
                thread_id,
                len(normalized_attachments),
                ",".join(
                    (
                        f'dataspace://{item["source_id"]}/{item["path"]}'
                        if item["type_code"] == "dataspace"
                        else workspace.to_user_virtual_path(user_id, item["path"])
                    )
                    for item in normalized_attachments
                ),
            )

        source_facts = _build_input_source_facts(message, request_id)
        if source_facts:
            input_content = f"{input_content}\n\n{source_facts}"

        messages = []
        injected = False
        for item in history:
            content = item["content"]
            if message_id is not None and item.get("id") == message_id:
                content = input_content
                injected = True

            messages.append({
                "role": item["role"],
                "content": content,
                # 稳定 id：同一历史消息在多轮/多次 astream 中只保留一份
                "id": f"db-{item['id']}",
            })

        if not injected:
            saved = save_message(user_id, thread_id, "user", message)
            saved_id = saved.get("id") if isinstance(saved, dict) else None
            messages.append({
                "role": "user",
                "content": input_content,
                "id": f"db-{saved_id}" if saved_id is not None else f"live-{request_id}",
            })

        before_outputs = workspace.snapshot_downloadables()

        return {
            "messages": messages,
        }, workspace, before_outputs

    def _log_stream_event(self, request_id: str, event_count: int, event: Any) -> dict[str, Any]:
        summary = _summarize_event(event)
        log.info(
            "agent event request_id=%s index=%s nodes=%s message_types=%s tool_calls=%s preview=%s",
            request_id,
            event_count,
            ",".join(summary["nodes"]) or "-",
            ",".join(summary["message_types"]) or "-",
            ",".join(summary["tool_calls"]) or "-",
            summary["preview"] or "-",
        )
        return summary

    def _log_request_finish(
        self,
        request_id: str,
        final_answer: str,
        token_usage: dict[str, Any] | None,
        latency: float,
    ) -> None:
        log.info(
            "request finished request_id=%s total_cost=%.2fs answer_chars=%s",
            request_id,
            latency,
            len(final_answer),
        )

        if token_usage:
            log.info(
                "llm_usage request_id=%s latency=%.2fs input_tokens=%s output_tokens=%s total_tokens=%s",
                request_id,
                latency,
                token_usage.get("prompt_tokens"),
                token_usage.get("completion_tokens"),
                token_usage.get("total_tokens"),
            )
        else:
            log.info(
                "llm_usage request_id=%s latency=%.2fs token_usage=unknown",
                request_id,
                latency,
            )

    def build_subagent_context(
        self,
        parent_thread_id: str,
        user_id: str,
        request_id: str,
        fork_reason: str | None = None,
        context_text: str | None = None,
    ) -> dict[str, Any]:
        return {
            "parent_thread_id": parent_thread_id,
            "user_id": user_id,
            "request_id": request_id,
            "fork_reason": fork_reason,
            "context_text": context_text,
        }

    def _is_skill_creator_route_response(self, content: Any) -> bool:
        return is_skill_creator_route_marker(_message_content_text(content))

    def _is_skill_creator_route_stream_artifact(self, content: Any) -> bool:
        return is_skill_creator_route_prefix(_message_content_text(content))

    def _is_dataset_route_response(self, content: Any) -> bool:
        return is_dataset_assistant_route_marker(_message_content_text(content))

    def _is_dataset_route_stream_artifact(self, content: Any) -> bool:
        return is_dataset_assistant_route_prefix(_message_content_text(content))

    def _is_route_stream_artifact(self, content: Any) -> bool:
        return (
            self._is_skill_creator_route_stream_artifact(content)
            or self._is_dataset_route_stream_artifact(content)
        )

    def _reset_checkpoint(self, thread_id: str) -> None:
        """清空上一轮 checkpoint。

        历史上下文统一由数据库消息提供（最近 N 条），checkpoint 若继续跨轮累积，
        会与数据库历史重复叠加，导致上下文无界增长并稀释 DAG 规划的约束。
        """
        agent = self.agent
        checkpointer = getattr(agent, "checkpointer", None) if agent is not None else None
        delete_thread = getattr(checkpointer, "delete_thread", None)
        if not callable(delete_thread):
            return
        try:
            delete_thread(thread_id)
            log.info("checkpoint reset thread_id=%s", thread_id)
        except Exception:
            log.warning("checkpoint reset failed thread_id=%s", thread_id, exc_info=True)

    @staticmethod
    def _flush_generated_skill_registration(request_id: str) -> None:
        """Sweep the generated skills directory and upsert into dag_skills.

        Called after a skill_creator handoff finishes, as a safety net in case
        the main agent skipped ``generate_piflow_skill.py`` and hand-wrote skill
        files. Idempotent — safe to run multiple times or when the unified
        entrypoint already registered everything. Never raises.
        """
        try:
            from runtime.skill_manage import update_generated_dag_skills_in_database

            result = update_generated_dag_skills_in_database()
            count = result.get("count", 0) if isinstance(result, dict) else 0
            if count:
                log.info(
                    "fallback skill registration finished request_id=%s new_count=%s",
                    request_id,
                    count,
                )
        except Exception:
            log.warning(
                "fallback skill registration failed request_id=%s",
                request_id,
                exc_info=True,
            )

    async def _validate_and_repair_pipeline(
        self,
        agent: Any,
        config: dict[str, Any],
        base_messages: list[dict[str, Any]],
        answer: str,
        token_usage: dict[str, Any] | None,
        request_id: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """对最终答复做 DAG 参数校验，不通过时做一次确定性修正重试。

        校验范围包含 workspace 算子与系统节点（source_stop/sink_stop 等）。
        校验前先确定性剔除未声明的参数；修正结果只替换 JSON 片段，保留原有解释文本。
        重试只收集事件、不产生流式增量，调用方通过 message 事件整体替换内容。
        """
        answer = strip_undeclared_params(answer)

        issues = validate_pipeline_answer(answer)
        if not issues:
            return answer, token_usage

        log.warning(
            "pipeline param validation failed request_id=%s issues=%s",
            request_id,
            " | ".join(issues),
        )

        repair_messages = _copy_messages(base_messages)
        repair_messages.insert(0, build_pipeline_correction_message(issues))

        repair_events: list[Any] = []
        try:
            async for event in agent.astream({"messages": repair_messages}, config=config):
                repair_events.append(event)
                self._log_stream_event(request_id, len(repair_events), event)
        except Exception:
            log.exception(
                "pipeline param repair failed request_id=%s thread_id=%s",
                request_id,
                config.get("configurable", {}).get("thread_id", "-"),
            )
            return answer, token_usage

        repaired, repaired_usage = _extract_final_response(repair_events)
        repaired = strip_undeclared_params(_normalize_pipeline_answer_for_ui(repaired))
        if not repaired:
            return answer, token_usage

        # 只替换 JSON 片段，保留原回答里的解释与结尾提示
        merged = merge_pipeline_answer(answer, repaired)
        remaining = validate_pipeline_answer(merged)
        if remaining:
            log.error(
                "pipeline param validation still failed request_id=%s issues=%s",
                request_id,
                " | ".join(remaining),
            )
            if len(remaining) >= len(issues):
                return answer, token_usage

        log.info(
            "pipeline param repaired request_id=%s remaining_issues=%s",
            request_id,
            len(remaining),
        )
        return merged, repaired_usage or token_usage

    async def spawn_background_subagent(
        self,
        task_name: str,
        runner: Callable[[], Awaitable[Any]],
        trace_id: str | None = None,
    ) -> asyncio.Task[Any]:
        async def _wrapped():
            emit_subagent_started({"task_name": task_name}, trace_id=trace_id)
            try:
                result = await runner()
                emit_subagent_finished(
                    {
                        "task_name": task_name,
                        "success": True,
                    },
                    trace_id=trace_id,
                )
                return result
            except Exception as exc:
                emit_subagent_finished(
                    {
                        "task_name": task_name,
                        "success": False,
                        "error": str(exc),
                    },
                    trace_id=trace_id,
                )
                raise

        task = asyncio.create_task(_wrapped(), name=task_name)
        return task

    def emit_subagent_progress(
        self,
        task_name: str,
        stage: str,
        trace_id: str | None = None,
        **payload: Any,
    ) -> None:
        emit_subagent_progress_event(
            {
                "task_name": task_name,
                "stage": stage,
                **payload,
            },
            trace_id=trace_id,
        )

    async def run(
        self,
        message: str,
        thread_id: str = "default",
        user_id: str = "default_user",
        attachments: list[Any] | None = None,
        request_id: str | None = None,
        message_id: int | None = None,
    ):
        start_total = time.time()
        request_id = request_id or "-"
        input_message, workspace, before_outputs = self._prepare_request(
            message,
            thread_id,
            user_id,
            request_id,
            attachments,
            message_id,
        )

        config = {
            "configurable": {
                "thread_id": thread_id,
                "user_id": user_id,
            }
        }

        agent = self.agent
        assert agent is not None

        # 清理上一轮 checkpoint：历史只以数据库消息为准，避免重复叠加
        self._reset_checkpoint(thread_id)

        events = []
        start_stream = time.time()
        event_count = 0
        pre_route_dataset = should_pre_route_dataset_intent(message)
        if pre_route_dataset:
            log.info(
                "dataset intent pre-routed request_id=%s thread_id=%s user_id=%s",
                request_id,
                thread_id,
                user_id,
            )

        try:
            async for event in _iter_agent_stream(
                agent,
                input_message,
                config,
                skip=pre_route_dataset,
            ):
                events.append(event)
                event_count += 1
                self._log_stream_event(request_id, event_count, event)
        except Exception:
            log.exception(
                "agent stream failed request_id=%s thread_id=%s user_id=%s",
                request_id,
                thread_id,
                user_id,
            )
            raise

        log.info(
            "agent stream finished request_id=%s cost=%.2fs event_count=%s",
            request_id,
            time.time() - start_stream,
            event_count,
        )

        new_files = workspace.detect_changed_downloadables(before_outputs)
        if new_files:
            events.append({
                "type": "artifact",
                "files": new_files,
            })
            log.info(
                "artifacts detected request_id=%s files=%s",
                request_id,
                ",".join(new_files),
            )

        final_answer, token_usage = _extract_final_response(events)
        if pre_route_dataset:
            final_answer = DATASET_ASSISTANT_ROUTE_MARKER
        elif not (
            self._is_dataset_route_response(final_answer)
            or self._is_skill_creator_route_response(final_answer)
        ):
            final_answer, token_usage = await self._validate_and_repair_pipeline(
                agent,
                config,
                input_message["messages"],
                final_answer,
                token_usage,
                request_id,
            )
        structured_payload: dict[str, Any] | None = None
        if self._is_dataset_route_response(final_answer):
            log.info(
                "subagent route selected request_id=%s thread_id=%s user_id=%s task=%s",
                request_id,
                thread_id,
                user_id,
                DATASET_ASSISTANT_TASK,
            )
            assert self.dataset_assistant_service is not None
            dataset_text, dataset_token_usage, _dataset_payload = await self.dataset_assistant_service.run(
                parent_thread_id=thread_id,
                user_id=user_id,
                request_id=request_id,
                messages=input_message["messages"],
            )
            if pre_route_dataset:
                # 纯数据集信息提问：预览结果直接作为最终答复，不再调用主 Agent，
                # 避免其 DAG 规划倾向把预览请求变成流水线编排
                final_answer = build_dataset_preview_reply(dataset_text)
                token_usage = dataset_token_usage
                structured_payload = _dataset_payload
            else:
                handoff_messages = _copy_messages(input_message["messages"])
                handoff_messages.insert(0, build_dataset_assistant_handoff_message(dataset_text))
                handoff_input = {"messages": handoff_messages}
                events = []
                event_count = 0
                start_stream = time.time()
                try:
                    async for event in agent.astream(handoff_input, config=config):
                        events.append(event)
                        event_count += 1
                        self._log_stream_event(request_id, event_count, event)
                except Exception:
                    log.exception(
                        "agent dataset handoff stream failed request_id=%s thread_id=%s user_id=%s",
                        request_id,
                        thread_id,
                        user_id,
                    )
                    raise

                log.info(
                    "agent dataset handoff stream finished request_id=%s cost=%.2fs event_count=%s",
                    request_id,
                    time.time() - start_stream,
                    event_count,
                )
                final_answer, token_usage = _extract_final_response(events)
                final_answer = resolve_dataset_handoff_final_answer(final_answer, dataset_text)
                if not token_usage:
                    token_usage = dataset_token_usage
                final_answer, token_usage = await self._validate_and_repair_pipeline(
                    agent,
                    config,
                    input_message["messages"],
                    final_answer,
                    token_usage,
                    request_id,
                )
        if self._is_skill_creator_route_response(final_answer):
            log.info(
                "subagent route selected request_id=%s thread_id=%s user_id=%s task=%s",
                request_id,
                thread_id,
                user_id,
                SKILL_CREATOR_TASK,
            )
            assert self.skill_creator_service is not None
            skill_creator_text, skill_creator_token_usage = await self.skill_creator_service.run(
                parent_thread_id=thread_id,
                user_id=user_id,
                request_id=request_id,
                messages=input_message["messages"],
            )
            handoff_messages = _copy_messages(input_message["messages"])
            handoff_messages.insert(0, build_skill_creator_handoff_message(skill_creator_text, thread_id, user_id))
            handoff_input = {"messages": handoff_messages}
            events = []
            event_count = 0
            start_stream = time.time()
            try:
                async for event in agent.astream(handoff_input, config=config):
                    events.append(event)
                    event_count += 1
                    self._log_stream_event(request_id, event_count, event)
            except Exception:
                log.exception(
                    "agent handoff stream failed request_id=%s thread_id=%s user_id=%s",
                    request_id,
                    thread_id,
                    user_id,
                )
                raise

            log.info(
                "agent handoff stream finished request_id=%s cost=%.2fs event_count=%s",
                request_id,
                time.time() - start_stream,
                event_count,
            )
            final_answer, token_usage = _extract_final_response(events)
            final_answer = resolve_handoff_final_answer(final_answer, skill_creator_text)
            if not token_usage:
                token_usage = skill_creator_token_usage
            final_answer, token_usage = await self._validate_and_repair_pipeline(
                agent,
                config,
                input_message["messages"],
                final_answer,
                token_usage,
                request_id,
            )

            # Best-effort fallback registration: in case the agent hand-wrote skill files
            # instead of calling generate_piflow_skill.py, sweep generated/ dir one more
            # time and upsert anything that was missed. Idempotent — safe to run even
            # when the unified entrypoint already registered everything.
            self._flush_generated_skill_registration(request_id)
        saved_message = save_message(user_id, thread_id, "assistant", final_answer)
        if structured_payload:
            try:
                save_message_payload(
                    (saved_message or {}).get("id"),
                    thread_id,
                    structured_payload,
                )
            except Exception:
                log.warning(
                    "dataset payload persist failed request_id=%s thread_id=%s",
                    request_id,
                    thread_id,
                    exc_info=True,
                )

        latency = time.time() - start_total
        self._log_request_finish(request_id, final_answer, token_usage, latency)
        return final_answer

    async def stream_chat(
        self,
        message: str,
        thread_id: str = "default",
        user_id: str = "default_user",
        attachments: list[Any] | None = None,
        request_id: str | None = None,
        message_id: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        start_total = time.time()
        request_id = request_id or "-"
        input_message, workspace, before_outputs = self._prepare_request(
            message,
            thread_id,
            user_id,
            request_id,
            attachments,
            message_id,
        )

        config = {
            "configurable": {
                "thread_id": thread_id,
                "user_id": user_id,
            }
        }

        agent = self.agent
        assert agent is not None

        # 清理上一轮 checkpoint：历史只以数据库消息为准，避免重复叠加
        self._reset_checkpoint(thread_id)

        yield {
            "type": "status",
            "stage": "started",
            "request_id": request_id,
            "thread_id": thread_id,
            "user_id": user_id,
        }

        start_stream = time.time()
        event_count = 0
        latest_answer = ""
        latest_reasoning = ""
        token_usage = None
        update_events: list[Any] = []
        pre_route_dataset = should_pre_route_dataset_intent(message)
        if pre_route_dataset:
            log.info(
                "dataset intent pre-routed request_id=%s thread_id=%s user_id=%s",
                request_id,
                thread_id,
                user_id,
            )

        try:
            async for stream_part in _iter_agent_stream(
                agent,
                input_message,
                config,
                skip=pre_route_dataset,
                stream_mode=["messages", "updates"],
            ):
                mode, payload = _split_stream_part(stream_part)

                if mode == "updates":
                    update_events.append(payload)
                    event_count += 1
                    summary = self._log_stream_event(request_id, event_count, payload)

                    yield {
                        "type": "agent_event",
                        "request_id": request_id,
                        "index": event_count,
                        "nodes": summary["nodes"],
                        "message_types": summary["message_types"],
                        "tool_calls": summary["tool_calls"],
                        "preview": summary["preview"],
                    }
                    continue

                if mode != "messages":
                    continue

                if (
                    not isinstance(payload, tuple)
                    or len(payload) != 2
                ):
                    continue

                message, metadata = payload
                if not _is_ai_message(message):
                    continue

                response_metadata = getattr(message, "response_metadata", None) or {}
                current_token_usage = response_metadata.get("token_usage")
                if current_token_usage:
                    token_usage = current_token_usage

                reasoning_piece = _extract_reasoning_text(message)
                reasoning_delta, latest_reasoning = _merge_text_delta(
                    latest_reasoning,
                    reasoning_piece,
                )
                if reasoning_delta:
                    yield {
                        "type": "reasoning_delta",
                        "request_id": request_id,
                        "delta": reasoning_delta,
                        "content": latest_reasoning,
                        "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                    }

                if getattr(message, "tool_call_chunks", None) or getattr(message, "tool_calls", None):
                    continue

                answer_piece = _message_content_text(getattr(message, "content", ""))
                answer_delta, latest_answer = _merge_text_delta(latest_answer, answer_piece)
                if answer_delta and not self._is_route_stream_artifact(latest_answer):
                    # 兜底过滤：防止路由标记泄露到用户消息中
                    previous_answer = latest_answer[:-len(answer_piece)] if answer_piece else latest_answer
                    safe_delta, safe_content = _normalized_stream_delta(previous_answer, latest_answer)
                    if not safe_delta:
                        continue
                    yield {
                        "type": "message_delta",
                        "request_id": request_id,
                        "delta": safe_delta,
                        "content": safe_content,
                        "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                    }
        except Exception:
            log.exception(
                "agent stream failed request_id=%s thread_id=%s user_id=%s",
                request_id,
                thread_id,
                user_id,
            )
            raise

        log.info(
            "agent stream finished request_id=%s cost=%.2fs event_count=%s",
            request_id,
            time.time() - start_stream,
            event_count,
        )

        if update_events:
            if not latest_reasoning:
                latest_reasoning = _extract_reasoning_from_event(update_events[-1])
            if not latest_answer:
                latest_answer, update_token_usage = _extract_final_response(update_events)
                if update_token_usage and not token_usage:
                    token_usage = update_token_usage

        if pre_route_dataset:
            latest_answer = DATASET_ASSISTANT_ROUTE_MARKER

        if self._is_dataset_route_response(latest_answer):
            log.info(
                "subagent route selected request_id=%s thread_id=%s user_id=%s task=%s",
                request_id,
                thread_id,
                user_id,
                DATASET_ASSISTANT_TASK,
            )
            passthrough_events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

            async def _push_event(event: dict[str, Any]) -> None:
                normalized_event = coerce_subagent_event_to_agent_event(
                    event,
                    preview_text=_preview_text,
                )
                if normalized_event is not None:
                    await passthrough_events.put(normalized_event)

            dataset_task = asyncio.create_task(
                self.dataset_assistant_service.run(
                    parent_thread_id=thread_id,
                    user_id=user_id,
                    request_id=request_id,
                    messages=input_message["messages"],
                    on_event=_push_event,
                )
            )

            while True:
                if dataset_task.done() and passthrough_events.empty():
                    break

                try:
                    event = await asyncio.wait_for(passthrough_events.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue

                if event is None:
                    continue
                yield event

            dataset_text, dataset_token_usage, dataset_payload = await dataset_task
            if pre_route_dataset:
                # 纯数据集信息提问：直接把预览结果返回给用户，跳过 handoff 与主 Agent 调用
                final_answer = build_dataset_preview_reply(dataset_text)
                # 结构化数据由后端从 MCP 工具返回体生成，只随数据集答复下发；
                # 其它答复不带 dataset 字段，保持既有前端逻辑不变。
                dataset_event = dataset_payload if dataset_payload else None
                if final_answer != latest_answer:
                    message_event: dict[str, Any] = {
                        "type": "message",
                        "request_id": request_id,
                        "content": final_answer,
                    }
                    if dataset_event:
                        message_event["dataset"] = dataset_event
                    yield message_event
                saved_message = save_message(user_id, thread_id, "assistant", final_answer)
                if dataset_event:
                    try:
                        save_message_payload(
                            (saved_message or {}).get("id"),
                            thread_id,
                            dataset_event,
                        )
                    except Exception:
                        log.warning(
                            "dataset payload persist failed request_id=%s thread_id=%s",
                            request_id,
                            thread_id,
                            exc_info=True,
                        )

                latency = time.time() - start_total
                self._log_request_finish(request_id, final_answer, dataset_token_usage, latency)
                done_event: dict[str, Any] = {
                    "type": "done",
                    "request_id": request_id,
                    "content": final_answer,
                    "token_usage": dataset_token_usage,
                    "latency_sec": round(latency, 3),
                }
                if dataset_event:
                    done_event["dataset"] = dataset_event
                yield done_event
                return

            handoff_messages = _copy_messages(input_message["messages"])
            handoff_messages.insert(0, build_dataset_assistant_handoff_message(dataset_text))
            handoff_input = {"messages": handoff_messages}
            latest_answer = ""
            latest_reasoning = ""
            token_usage = dataset_token_usage
            update_events = []
            event_count = 0

            try:
                async for stream_part in agent.astream(
                    handoff_input,
                    config=config,
                    stream_mode=["messages", "updates"],
                ):
                    mode, payload = _split_stream_part(stream_part)

                    if mode == "updates":
                        update_events.append(payload)
                        event_count += 1
                        summary = self._log_stream_event(request_id, event_count, payload)

                        yield {
                            "type": "agent_event",
                            "request_id": request_id,
                            "index": event_count,
                            "nodes": summary["nodes"],
                            "message_types": summary["message_types"],
                            "tool_calls": summary["tool_calls"],
                            "preview": summary["preview"],
                        }
                        continue

                    if mode != "messages":
                        continue

                    if not isinstance(payload, tuple) or len(payload) != 2:
                        continue

                    message, metadata = payload
                    if not _is_ai_message(message):
                        continue

                    response_metadata = getattr(message, "response_metadata", None) or {}
                    current_token_usage = response_metadata.get("token_usage")
                    if current_token_usage:
                        token_usage = current_token_usage

                    reasoning_piece = _extract_reasoning_text(message)
                    reasoning_delta, latest_reasoning = _merge_text_delta(
                        latest_reasoning,
                        reasoning_piece,
                    )
                    if reasoning_delta:
                        yield {
                            "type": "reasoning_delta",
                            "request_id": request_id,
                            "delta": reasoning_delta,
                            "content": latest_reasoning,
                            "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                        }

                    if getattr(message, "tool_call_chunks", None) or getattr(message, "tool_calls", None):
                        continue

                    answer_piece = _message_content_text(getattr(message, "content", ""))
                    answer_delta, latest_answer = _merge_text_delta(latest_answer, answer_piece)
                    if answer_delta and not self._is_route_stream_artifact(latest_answer):
                        # 兜底过滤：防止路由标记泄露到用户消息中
                        previous_answer = latest_answer[:-len(answer_piece)] if answer_piece else latest_answer
                        safe_delta, safe_content = _normalized_stream_delta(previous_answer, latest_answer)
                        if not safe_delta:
                            continue
                        yield {
                            "type": "message_delta",
                            "request_id": request_id,
                            "delta": safe_delta,
                            "content": safe_content,
                            "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                        }
            except Exception:
                log.exception(
                    "agent dataset handoff stream failed request_id=%s thread_id=%s user_id=%s",
                    request_id,
                    thread_id,
                    user_id,
                )
                raise

            if update_events:
                if not latest_reasoning:
                    latest_reasoning = _extract_reasoning_from_event(update_events[-1])
                if not latest_answer:
                    latest_answer, update_token_usage = _extract_final_response(update_events)
                    if update_token_usage and not token_usage:
                        token_usage = update_token_usage

            # dataset handoff 之后主 agent 仍可能路由到 skill_creator，继续走既有分支处理
            if not self._is_skill_creator_route_response(latest_answer):
                final_answer = _normalize_pipeline_answer_for_ui(
                    resolve_dataset_handoff_final_answer(latest_answer, dataset_text)
                )
                final_answer, token_usage = await self._validate_and_repair_pipeline(
                    agent,
                    config,
                    input_message["messages"],
                    final_answer,
                    token_usage,
                    request_id,
                )
                # 结构化数据只跟随"数据集答复"；若最终答复是 DAG，则不带 dataset
                dataset_event = (
                    dataset_payload
                    if dataset_payload and not _try_extract_pipeline_json_object(final_answer)
                    else None
                )
                if final_answer != latest_answer:
                    message_event: dict[str, Any] = {
                        "type": "message",
                        "request_id": request_id,
                        "content": final_answer,
                    }
                    if dataset_event:
                        message_event["dataset"] = dataset_event
                    yield message_event
                saved_message = save_message(user_id, thread_id, "assistant", final_answer)
                if dataset_event:
                    try:
                        save_message_payload(
                            (saved_message or {}).get("id"),
                            thread_id,
                            dataset_event,
                        )
                    except Exception:
                        log.warning(
                            "dataset payload persist failed request_id=%s thread_id=%s",
                            request_id,
                            thread_id,
                            exc_info=True,
                        )

                latency = time.time() - start_total
                self._log_request_finish(request_id, final_answer, token_usage, latency)
                done_event: dict[str, Any] = {
                    "type": "done",
                    "request_id": request_id,
                    "content": final_answer,
                    "token_usage": token_usage,
                    "latency_sec": round(latency, 3),
                }
                if dataset_event:
                    done_event["dataset"] = dataset_event
                yield done_event
                return

        if self._is_skill_creator_route_response(latest_answer):
            log.info(
                "subagent route selected request_id=%s thread_id=%s user_id=%s task=%s",
                request_id,
                thread_id,
                user_id,
                SKILL_CREATOR_TASK,
            )
            passthrough_events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

            async def _push_event(event: dict[str, Any]) -> None:
                normalized_event = coerce_subagent_event_to_agent_event(
                    event,
                    preview_text=_preview_text,
                )
                if normalized_event is not None:
                    await passthrough_events.put(normalized_event)

            skill_creator_task = asyncio.create_task(
                self.skill_creator_service.run(
                    parent_thread_id=thread_id,
                    user_id=user_id,
                    request_id=request_id,
                    messages=input_message["messages"],
                    on_event=_push_event,
                )
            )

            while True:
                if skill_creator_task.done() and passthrough_events.empty():
                    break

                try:
                    event = await asyncio.wait_for(passthrough_events.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue

                if event is None:
                    continue
                yield event

            skill_creator_text, skill_creator_token_usage = await skill_creator_task
            handoff_messages = _copy_messages(input_message["messages"])
            handoff_messages.insert(0, build_skill_creator_handoff_message(skill_creator_text, thread_id, user_id))
            handoff_input = {"messages": handoff_messages}
            latest_answer = ""
            latest_reasoning = ""
            token_usage = skill_creator_token_usage
            update_events = []
            event_count = 0

            try:
                async for stream_part in agent.astream(
                    handoff_input,
                    config=config,
                    stream_mode=["messages", "updates"],
                ):
                    mode, payload = _split_stream_part(stream_part)

                    if mode == "updates":
                        update_events.append(payload)
                        event_count += 1
                        summary = self._log_stream_event(request_id, event_count, payload)

                        yield {
                            "type": "agent_event",
                            "request_id": request_id,
                            "index": event_count,
                            "nodes": summary["nodes"],
                            "message_types": summary["message_types"],
                            "tool_calls": summary["tool_calls"],
                            "preview": summary["preview"],
                        }
                        continue

                    if mode != "messages":
                        continue

                    if not isinstance(payload, tuple) or len(payload) != 2:
                        continue

                    message, metadata = payload
                    if not _is_ai_message(message):
                        continue

                    response_metadata = getattr(message, "response_metadata", None) or {}
                    current_token_usage = response_metadata.get("token_usage")
                    if current_token_usage:
                        token_usage = current_token_usage

                    reasoning_piece = _extract_reasoning_text(message)
                    reasoning_delta, latest_reasoning = _merge_text_delta(
                        latest_reasoning,
                        reasoning_piece,
                    )
                    if reasoning_delta:
                        yield {
                            "type": "reasoning_delta",
                            "request_id": request_id,
                            "delta": reasoning_delta,
                            "content": latest_reasoning,
                            "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                        }

                    if getattr(message, "tool_call_chunks", None) or getattr(message, "tool_calls", None):
                        continue

                    answer_piece = _message_content_text(getattr(message, "content", ""))
                    answer_delta, latest_answer = _merge_text_delta(latest_answer, answer_piece)
                    if answer_delta and not self._is_route_stream_artifact(latest_answer):
                        # 兜底过滤：防止路由标记泄露到用户消息中
                        previous_answer = latest_answer[:-len(answer_piece)] if answer_piece else latest_answer
                        safe_delta, safe_content = _normalized_stream_delta(previous_answer, latest_answer)
                        if not safe_delta:
                            continue
                        yield {
                            "type": "message_delta",
                            "request_id": request_id,
                            "delta": safe_delta,
                            "content": safe_content,
                            "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                        }
            except Exception:
                log.exception(
                    "agent handoff stream failed request_id=%s thread_id=%s user_id=%s",
                    request_id,
                    thread_id,
                    user_id,
                )
                raise

            if update_events:
                if not latest_reasoning:
                    latest_reasoning = _extract_reasoning_from_event(update_events[-1])
                if not latest_answer:
                    latest_answer, update_token_usage = _extract_final_response(update_events)
                    if update_token_usage and not token_usage:
                        token_usage = update_token_usage

            final_answer = _normalize_pipeline_answer_for_ui(
                resolve_handoff_final_answer(latest_answer, skill_creator_text)
            )
            final_answer, token_usage = await self._validate_and_repair_pipeline(
                agent,
                config,
                input_message["messages"],
                final_answer,
                token_usage,
                request_id,
            )

            # Best-effort fallback registration (same guard as run() method)
            self._flush_generated_skill_registration(request_id)
            if final_answer != latest_answer:
                yield {
                    "type": "message",
                    "request_id": request_id,
                    "content": final_answer,
                }
            save_message(user_id, thread_id, "assistant", final_answer)

            latency = time.time() - start_total
            self._log_request_finish(request_id, final_answer, token_usage, latency)
            yield {
                "type": "done",
                "request_id": request_id,
                "content": final_answer,
                "token_usage": token_usage,
                "latency_sec": round(latency, 3),
            }
            return

        new_files = workspace.detect_changed_downloadables(before_outputs)
        if new_files:
            log.info(
                "artifacts detected request_id=%s files=%s",
                request_id,
                ",".join(new_files),
            )
            yield {
                "type": "artifact",
                "request_id": request_id,
                "files": new_files,
            }

        normalized_answer = _normalize_pipeline_answer_for_ui(latest_answer)
        normalized_answer, token_usage = await self._validate_and_repair_pipeline(
            agent,
            config,
            input_message["messages"],
            normalized_answer,
            token_usage,
            request_id,
        )
        if normalized_answer != latest_answer:
            yield {
                "type": "message",
                "request_id": request_id,
                "content": normalized_answer,
            }
        latest_answer = normalized_answer
        save_message(user_id, thread_id, "assistant", latest_answer)

        latency = time.time() - start_total
        self._log_request_finish(request_id, latest_answer, token_usage, latency)

        yield {
            "type": "done",
            "request_id": request_id,
            "content": latest_answer,
            "token_usage": token_usage,
            "latency_sec": round(latency, 3),
        }

    async def stream(self, message: str, thread_id: str = "default"):
        registry.begin_request()

        config = {
            "configurable": {
                "thread_id": thread_id
            }
        }

        input_message = {
            "messages": [
                {
                    "role": "user",
                    "content": message
                }
            ]
        }

        agent = self.agent
        assert agent is not None

        async for event in agent.astream(input_message, config=config):
            yield event

    async def shutdown(self):
        log.info("shutting down Agent Runtime")
        await close_corpus_mcp_client()
        await close_dataspace_mcp_client()
        await self.mcp_runtime.shutdown()
        log.info("shutdown complete")
