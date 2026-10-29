from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Awaitable, Callable

from agents.subagent.dataset_assistant.factory import (
    DatasetAssistantAgentFactory,
    build_transient_thread_id,
)
from services.subagent.dataset_assistant.payload import (
    DATASET_TOOL_NAMES,
    build_dataset_payload,
    parse_tool_result,
)

DATASET_ASSISTANT_TASK = "dataset_assistant"

log = logging.getLogger("flow.dataset_assistant")


def _collect_tool_activity(
    payload: Any,
    entries_by_call_id: dict[str, dict[str, Any]],
    ordered_entries: list[dict[str, Any]],
) -> None:
    """从 subagent 的 updates 中提取数据集工具调用与返回体。

    返回体是 MCP 工具的 JSON 文本，后续由 payload 层转换为前端契约，
    不再依赖 LLM 转述。
    """
    if not isinstance(payload, dict):
        return

    for update in payload.values():
        if not isinstance(update, dict):
            continue
        # 中间件（如 PatchToolCallsMiddleware）会用 langgraph 的 Overwrite 覆盖
        # messages，这种值不可迭代，必须跳过。
        messages = update.get("messages")
        if not isinstance(messages, (list, tuple)):
            continue

        for message in messages:
            message_type = getattr(message, "type", "")
            if message_type == "ai":
                tool_calls = getattr(message, "tool_calls", None)
                if not isinstance(tool_calls, (list, tuple)):
                    continue
                for tool_call in tool_calls:
                    if not isinstance(tool_call, dict):
                        continue
                    name = str(tool_call.get("name") or "")
                    if name not in DATASET_TOOL_NAMES:
                        continue
                    entry = {
                        "name": name,
                        "args": tool_call.get("args") or {},
                        "result": None,
                        "error": None,
                    }
                    ordered_entries.append(entry)
                    call_id = str(tool_call.get("id") or "")
                    if call_id:
                        entries_by_call_id[call_id] = entry
                continue

            if message_type != "tool":
                continue

            name = str(getattr(message, "name", "") or "")
            if name not in DATASET_TOOL_NAMES:
                continue

            call_id = str(getattr(message, "tool_call_id", "") or "")
            entry = entries_by_call_id.get(call_id)
            if entry is None:
                entry = {"name": name, "args": {}, "result": None, "error": None}
                ordered_entries.append(entry)
                if call_id:
                    entries_by_call_id[call_id] = entry

            result, error = parse_tool_result(getattr(message, "content", ""))
            entry["result"] = result
            entry["error"] = error


def _reset_subagent_checkpoint(agent: Any, thread_id: str) -> None:
    """清空 subagent 上一轮 checkpoint。

    subagent 的历史同样由主线程数据库消息提供，checkpoint 若跨轮累积会让数据集预览
    结果反复叠加，挤占上下文；因此每次执行前重置，只保留当次请求内的工具消息。
    """
    checkpointer = getattr(agent, "checkpointer", None)
    delete_thread = getattr(checkpointer, "delete_thread", None)
    if not callable(delete_thread):
        return
    try:
        delete_thread(thread_id)
    except Exception:
        log.warning(
            "dataset subagent checkpoint reset failed thread_id=%s", thread_id, exc_info=True
        )


class DatasetAssistantService:
    def __init__(
        self,
        *,
        dataset_assistant_agent: Any,
        emit_subagent_progress: Callable[..., None],
        spawn_background_subagent: Callable[..., Awaitable[Any]],
        log_stream_event: Callable[[str, int, Any], dict[str, Any]],
        split_stream_part: Callable[[Any], tuple[str | None, Any]],
        is_ai_message: Callable[[Any], bool],
        extract_reasoning_text: Callable[[Any], str],
        merge_text_delta: Callable[[str, str], tuple[str, str]],
        message_content_text: Callable[[Any], str],
        extract_reasoning_from_event: Callable[[Any], str],
        extract_final_response: Callable[[list[Any]], tuple[str, dict[str, Any] | None]],
        preview_text: Callable[[Any], str],
    ) -> None:
        self.dataset_assistant_agent = dataset_assistant_agent
        self._emit_subagent_progress = emit_subagent_progress
        self._spawn_background_subagent = spawn_background_subagent
        self._log_stream_event = log_stream_event
        self._split_stream_part = split_stream_part
        self._is_ai_message = is_ai_message
        self._extract_reasoning_text = extract_reasoning_text
        self._merge_text_delta = merge_text_delta
        self._message_content_text = message_content_text
        self._extract_reasoning_from_event = extract_reasoning_from_event
        self._extract_final_response = extract_final_response
        self._preview_text = preview_text

    def build_context(
        self,
        *,
        parent_thread_id: str,
        user_id: str,
        request_id: str,
    ) -> dict[str, str]:
        subagent_thread_id = build_transient_thread_id("dataset_assistant")
        return {
            "parent_thread_id": parent_thread_id,
            "user_id": user_id,
            "request_id": request_id,
            "fork_reason": "user_requested_dataset_assistant",
            "context_text": f"Parent thread id: {parent_thread_id}\nSubagent thread id: {subagent_thread_id}",
        }

    def build_subagent_input(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "messages": [
                {
                    "role": item.get("role", ""),
                    "content": item.get("content", ""),
                }
                for item in messages
            ],
        }

    async def run(
        self,
        *,
        parent_thread_id: str,
        user_id: str,
        request_id: str,
        messages: list[dict[str, Any]],
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        """运行数据集子 agent。

        返回 ``(答案文本, token 用量, 数据集 payload)``；没有数据集工具调用时
        payload 为 None，前端不应收到 ``dataset`` 字段。
        """
        context = self.build_context(
            parent_thread_id=parent_thread_id,
            user_id=user_id,
            request_id=request_id,
        )
        task_name = DATASET_ASSISTANT_TASK
        subagent_thread_id = str(context["context_text"]).split("Subagent thread id: ", 1)[1]
        subagent_request_id = f"{request_id}:{uuid.uuid4().hex[:8]}"
        subagent = (
            self.dataset_assistant_agent
            or await DatasetAssistantAgentFactory.create_agent_async(
                context_text=context["context_text"],
            )
        )
        _reset_subagent_checkpoint(subagent, parent_thread_id)
        subagent_input = self.build_subagent_input(messages)
        subagent_config = {
            "configurable": {
                "thread_id": parent_thread_id,
                "user_id": user_id,
            }
        }
        latest_answer = ""
        latest_reasoning = ""
        token_usage = None
        update_events: list[Any] = []
        event_count = 0
        start_stream = time.time()
        tool_entries: list[dict[str, Any]] = []
        entries_by_call_id: dict[str, dict[str, Any]] = {}

        async def _emit(event: dict[str, Any]) -> None:
            if on_event is not None:
                await on_event(event)

        self._emit_subagent_progress(
            task_name,
            "preparing",
            trace_id=subagent_request_id,
            parent_thread_id=parent_thread_id,
            subagent_thread_id=subagent_thread_id,
        )
        await _emit(
            {
                "type": "subagent_status",
                "request_id": request_id,
                "task_name": task_name,
                "stage": "preparing",
                "parent_thread_id": parent_thread_id,
                "subagent_thread_id": subagent_thread_id,
            }
        )

        async def _runner() -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
            nonlocal latest_answer, latest_reasoning, token_usage, event_count

            self._emit_subagent_progress(
                task_name,
                "running",
                trace_id=subagent_request_id,
                parent_thread_id=parent_thread_id,
                subagent_thread_id=subagent_thread_id,
            )
            await _emit(
                {
                    "type": "subagent_status",
                    "request_id": request_id,
                    "task_name": task_name,
                    "stage": "running",
                    "parent_thread_id": parent_thread_id,
                    "subagent_thread_id": subagent_thread_id,
                }
            )

            async for stream_part in subagent.astream(
                subagent_input,
                config=subagent_config,
                stream_mode=["messages", "updates"],
            ):
                mode, payload = self._split_stream_part(stream_part)

                if mode == "updates":
                    update_events.append(payload)
                    _collect_tool_activity(payload, entries_by_call_id, tool_entries)
                    event_count += 1
                    summary = self._log_stream_event(subagent_request_id, event_count, payload)
                    self._emit_subagent_progress(
                        task_name,
                        "event",
                        trace_id=subagent_request_id,
                        parent_thread_id=parent_thread_id,
                        subagent_thread_id=subagent_thread_id,
                        index=event_count,
                        preview=summary["preview"],
                    )
                    await _emit(
                        {
                            "type": "subagent_event",
                            "request_id": request_id,
                            "task_name": task_name,
                            "index": event_count,
                            "parent_thread_id": parent_thread_id,
                            "subagent_thread_id": subagent_thread_id,
                            "nodes": summary["nodes"],
                            "message_types": summary["message_types"],
                            "tool_calls": summary["tool_calls"],
                            "preview": summary["preview"],
                        }
                    )
                    continue

                if mode != "messages":
                    continue

                if not isinstance(payload, tuple) or len(payload) != 2:
                    continue

                sub_message, metadata = payload
                if not self._is_ai_message(sub_message):
                    continue

                response_metadata = getattr(sub_message, "response_metadata", None) or {}
                current_token_usage = response_metadata.get("token_usage")
                if current_token_usage:
                    token_usage = current_token_usage

                reasoning_piece = self._extract_reasoning_text(sub_message)
                reasoning_delta, latest_reasoning = self._merge_text_delta(
                    latest_reasoning,
                    reasoning_piece,
                )
                if reasoning_delta:
                    self._emit_subagent_progress(
                        task_name,
                        "reasoning",
                        trace_id=subagent_request_id,
                        parent_thread_id=parent_thread_id,
                        subagent_thread_id=subagent_thread_id,
                        preview=self._preview_text(reasoning_delta),
                    )
                    await _emit(
                        {
                            "type": "subagent_reasoning_delta",
                            "request_id": request_id,
                            "task_name": task_name,
                            "delta": reasoning_delta,
                            "content": latest_reasoning,
                            "parent_thread_id": parent_thread_id,
                            "subagent_thread_id": subagent_thread_id,
                            "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                        }
                    )

                if getattr(sub_message, "tool_call_chunks", None) or getattr(sub_message, "tool_calls", None):
                    continue

                answer_piece = self._message_content_text(getattr(sub_message, "content", ""))
                answer_delta, latest_answer = self._merge_text_delta(latest_answer, answer_piece)
                if answer_delta:
                    self._emit_subagent_progress(
                        task_name,
                        "summarizing",
                        trace_id=subagent_request_id,
                        parent_thread_id=parent_thread_id,
                        subagent_thread_id=subagent_thread_id,
                        preview=self._preview_text(answer_delta),
                    )
                    await _emit(
                        {
                            "type": "subagent_message_delta",
                            "request_id": request_id,
                            "task_name": task_name,
                            "delta": answer_delta,
                            "content": latest_answer,
                            "parent_thread_id": parent_thread_id,
                            "subagent_thread_id": subagent_thread_id,
                            "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                        }
                    )

            if update_events:
                if not latest_reasoning:
                    latest_reasoning = self._extract_reasoning_from_event(update_events[-1])
                if not latest_answer:
                    latest_answer, update_token_usage = self._extract_final_response(update_events)
                    if update_token_usage and not token_usage:
                        token_usage = update_token_usage

            self._emit_subagent_progress(
                task_name,
                "completed",
                trace_id=subagent_request_id,
                parent_thread_id=parent_thread_id,
                subagent_thread_id=subagent_thread_id,
                answer_chars=len(latest_answer),
            )
            await _emit(
                {
                    "type": "subagent_status",
                    "request_id": request_id,
                    "task_name": task_name,
                    "stage": "completed",
                    "parent_thread_id": parent_thread_id,
                    "subagent_thread_id": subagent_thread_id,
                    "answer_chars": len(latest_answer),
                }
            )
            return latest_answer, token_usage, build_dataset_payload(tool_entries)

        task = await self._spawn_background_subagent(
            task_name,
            _runner,
            trace_id=subagent_request_id,
        )
        try:
            return await task
        finally:
            self._emit_subagent_progress(
                task_name,
                "destroyed",
                trace_id=subagent_request_id,
                parent_thread_id=parent_thread_id,
                subagent_thread_id=subagent_thread_id,
            )
            await _emit(
                {
                    "type": "subagent_status",
                    "request_id": request_id,
                    "task_name": task_name,
                    "stage": "destroyed",
                    "parent_thread_id": parent_thread_id,
                    "subagent_thread_id": subagent_thread_id,
                }
            )
