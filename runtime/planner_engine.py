import asyncio
import importlib.util
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, AsyncIterator
import uuid

from agents.skill_planner.factory import SkillPlannerAgentFactory
from runtime.engine import (
    _extract_final_response,
    _extract_reasoning_text,
    _is_ai_message,
    _merge_text_delta,
    _message_content_text,
    _split_stream_part,
    _summarize_event,
)
from runtime.workspace_manager import WorkspaceManager


log = logging.getLogger("flow.planner_engine")

PLANNER_EXECUTE_SPEC_MARKER = "__PIFLOW_PLANNER_EXECUTE_SPEC__"
_PLANNER_SKILL_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "workspace"
    / "skills"
    / "planner"
    / "piflow-skill-generator_planner"
    / "scripts"
    / "generate_piflow_skill.py"
)


def _extract_execution_spec(answer: str) -> dict[str, Any] | None:
    if PLANNER_EXECUTE_SPEC_MARKER not in answer:
        return None

    _, raw_spec = answer.split(PLANNER_EXECUTE_SPEC_MARKER, 1)
    raw_spec = raw_spec.strip()
    if raw_spec.startswith("```json"):
        raw_spec = raw_spec.removeprefix("```json").strip()
    if raw_spec.endswith("```"):
        raw_spec = raw_spec[:-3].strip()

    spec = json.loads(raw_spec)
    if not isinstance(spec, dict):
        raise ValueError("planner execution spec must be a JSON object")
    return spec


def _generate_planner_skill(spec: dict[str, Any], thread_id: str) -> dict[str, Any]:
    if not _PLANNER_SKILL_SCRIPT.is_file():
        raise FileNotFoundError(f"planner skill entrypoint not found: {_PLANNER_SKILL_SCRIPT}")

    module_spec = importlib.util.spec_from_file_location("piflow_planner_skill", _PLANNER_SKILL_SCRIPT)
    if module_spec is None or module_spec.loader is None:
        raise RuntimeError("unable to load planner skill entrypoint")

    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    output_root = module.resolve_output_root(str(spec.get("output_root") or module.DEFAULT_OUTPUT_ROOT))
    return module.generate(spec, output_root, bool(spec.get("overwrite", False)), thread_id)


def _format_execution_result(result: dict[str, Any]) -> str:
    return "\n".join(
        part
        for part in (
            "Skill 已生成并注册。",
            f"- 目录：{result.get('skill_dir', '')}",
            f"- 定义：{result.get('skill_md', '')}",
            f"- DAG skill ID：{result.get('dag_skill_id') or '未返回'}",
        )
        if part
    )


def _skill_followup_prompt(result: dict[str, Any]) -> str:
    prompt = result.get("followup_prompt")
    return prompt.strip() if isinstance(prompt, str) else ""


_PLANNER_UPLOAD_TTL_SECONDS = 24 * 60 * 60
_MAX_PLANNER_ATTACHMENT_BYTES = 20 * 1024 * 1024
_UNSAFE_THREAD_ID_CHARS = re.compile(r"[^A-Za-z0-9_.-]+")


def _planner_upload_prefix(workspace: WorkspaceManager) -> str:
    relative = (workspace.temp / "planner").resolve().relative_to(workspace.root.resolve())
    return "/" + "/".join(relative.parts) + "/"


def _extract_document_text(path: Path) -> str | None:
    """Convert docx/pdf into plain text; return None when conversion is unavailable."""
    suffix = path.suffix.lower()
    if suffix == ".docx":
        try:
            from docx import Document

            document = Document(str(path))
            return "\n".join(p.text for p in document.paragraphs if p.text.strip())
        except Exception:
            return None
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            return "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception:
            return None
    return None


def _safe_thread_dir_name(thread_id: str) -> str:
    return _UNSAFE_THREAD_ID_CHARS.sub("_", (thread_id or "").strip()).strip("._") or "default"


def _prune_expired_planner_uploads(upload_root: Path) -> None:
    deadline = time.time() - _PLANNER_UPLOAD_TTL_SECONDS
    if not upload_root.is_dir():
        return

    for thread_dir in upload_root.iterdir():
        if not thread_dir.is_dir():
            continue
        for file_path in thread_dir.iterdir():
            try:
                if file_path.is_file() and file_path.stat().st_mtime < deadline:
                    file_path.unlink()
            except OSError:
                continue
        try:
            if not any(thread_dir.iterdir()):
                thread_dir.rmdir()
        except OSError:
            continue


def save_planner_attachment(
    thread_id: str,
    filename: str,
    content: bytes,
    workspace: WorkspaceManager | None = None,
) -> dict[str, str]:
    """Store a planner attachment under workspace/temp/planner/<thread_id>/."""
    safe_name = Path(filename or "").name.strip()
    if not safe_name:
        raise ValueError("filename is required")
    if len(content) > _MAX_PLANNER_ATTACHMENT_BYTES:
        raise ValueError("attachment exceeds the 20MB limit")

    workspace = workspace or WorkspaceManager()
    workspace.ensure_workspace()

    temp_root = workspace.temp.resolve()
    upload_root = (workspace.temp / "planner").resolve()
    thread_dir = (upload_root / _safe_thread_dir_name(thread_id)).resolve()
    try:
        thread_dir.relative_to(temp_root)
    except ValueError as exc:
        raise ValueError("thread_id is invalid") from exc

    _prune_expired_planner_uploads(upload_root)
    thread_dir.mkdir(parents=True, exist_ok=True)

    stored_name = f"{uuid.uuid4().hex[:8]}_{safe_name}"
    destination = (thread_dir / stored_name).resolve()
    try:
        destination.relative_to(temp_root)
    except ValueError as exc:
        raise ValueError("filename is invalid") from exc
    destination.write_bytes(content)

    virtual_path = f"{_planner_upload_prefix(workspace)}{thread_dir.name}/{stored_name}"
    text_path = ""
    if destination.suffix.lower() in {".docx", ".pdf"}:
        extracted = _extract_document_text(destination)
        if extracted and extracted.strip():
            sidecar = destination.with_name(f"{destination.name}.txt")
            sidecar.write_text(extracted, encoding="utf-8")
            text_path = f"{_planner_upload_prefix(workspace)}{thread_dir.name}/{sidecar.name}"

    return {
        "id": stored_name.split("_", 1)[0],
        "name": safe_name,
        "path": virtual_path,
        "text_path": text_path,
    }


def _normalize_planner_attachments(
    attachments: list[Any] | None,
    workspace: WorkspaceManager,
) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    upload_prefix = _planner_upload_prefix(workspace)
    for item in attachments or []:
        if isinstance(item, str):
            path, text_path, name = item.strip(), "", ""
        elif isinstance(item, dict):
            path = str(item.get("path") or "").strip()
            text_path = str(item.get("text_path") or "").strip()
            name = str(item.get("name") or "").strip()
        else:
            continue

        if not path.startswith(upload_prefix):
            continue
        try:
            workspace.resolve_virtual_path(path)
        except ValueError:
            continue

        if text_path:
            if not text_path.startswith(upload_prefix):
                text_path = ""
            else:
                try:
                    workspace.resolve_virtual_path(text_path)
                except ValueError:
                    text_path = ""

        normalized.append({
            "path": path,
            "text_path": text_path,
            "name": name or Path(path).name,
        })
    return normalized


def _build_planner_attachment_context(attachments: list[dict[str, str]]) -> str:
    if not attachments:
        return ""

    lines = [
        "本次请求上传了以下附件。开始设计 skill 前，请先读取它们：",
        "1. 使用 read_file 逐个读取附件；有“文本提取”路径时优先读取它（docx/pdf 已转换为纯文本）。",
        "2. 附件内容优先于用户口头简述；附件里已经写明的参数、字段、格式和实现逻辑不要重复追问。",
        "3. 如果附件包含可复用的代码或脚本，请以其核心逻辑生成 skill 的 scripts 入口实现。",
        "4. 不要扫描 workspace 中的其他文件，也不要追问该使用哪个附件。",
    ]
    for index, item in enumerate(attachments, start=1):
        lines.append(f'\n## 附件 {index}：{item["name"]}\n- 文件路径：{item["path"]}')
        if item["text_path"]:
            lines.append(f'- 文本提取：{item["text_path"]}')

    return "\n".join(lines)


class PlannerEngine:
    def __init__(self) -> None:
        self.agent = None
        self.initialized = False

    async def initialize(self) -> None:
        if self.initialized:
            return

        self.agent = SkillPlannerAgentFactory.create_agent()
        self.initialized = True
        log.info("Planner Runtime initialized")

    def _prepare_request(
        self,
        message: str,
        thread_id: str,
        user_id: str,
        request_id: str,
        attachments: list[Any] | None = None,
    ) -> tuple[dict[str, list[dict[str, str]]], WorkspaceManager, dict[str, tuple[int, int]]]:
        workspace = WorkspaceManager()
        normalized_attachments = _normalize_planner_attachments(attachments, workspace)
        attachment_context = _build_planner_attachment_context(normalized_attachments)
        input_content = message
        if attachment_context:
            input_content = f"{message}\n\n{attachment_context}"
            log.info(
                "planner attachments injected request_id=%s thread_id=%s attachment_count=%s attachments=%s",
                request_id,
                thread_id,
                len(normalized_attachments),
                ",".join(item["path"] for item in normalized_attachments),
            )

        # PlannerEngine intentionally does not persist planner chats.
        # history = get_content_messages(thread_id)
        # if not history:
        #     create_thread(user_id, thread_id, message[:30])
        # update_thread_time(thread_id)
        # save_message(user_id, thread_id, "user", message)

        return {"messages": [{"role": "user", "content": input_content}]}, workspace, workspace.snapshot_downloadables()

    @staticmethod
    def _config(thread_id: str, user_id: str) -> dict[str, dict[str, str]]:
        return {"configurable": {"thread_id": thread_id, "user_id": user_id}}

    def _require_agent(self):
        if self.agent is None:
            raise RuntimeError("planner agent is not initialized")
        return self.agent

    async def _reply_with_skill_context(self, reference: str, thread_id: str, user_id: str) -> str:
        """Let the planner interpret a skill-provided continuation without owning its policy."""
        events: list[Any] = []
        input_message = {
            "messages": [{
                "role": "user",
                "content": f"以下是工具执行后的参考上下文，请据此继续回复当前请求：\n\n{reference}",
            }]
        }
        async for event in self._require_agent().astream(input_message, config=self._config(thread_id, user_id)):
            events.append(event)
        answer, _ = _extract_final_response(events)
        return answer

    async def run(
        self,
        message: str,
        thread_id: str = "default",
        user_id: str = "default_user",
        attachments: list[Any] | None = None,
        request_id: str | None = None,
    ) -> str:
        request_id = request_id or "-"
        input_message, workspace, before_outputs = self._prepare_request(
            message, thread_id, user_id, request_id, attachments
        )
        events: list[Any] = []
        agent = self._require_agent()

        log.info("planner request started request_id=%s thread_id=%s user_id=%s", request_id, thread_id, user_id)
        async for event in agent.astream(input_message, config=self._config(thread_id, user_id)):
            events.append(event)

        changed_files = workspace.detect_changed_downloadables(before_outputs)
        if changed_files:
            log.info("planner artifacts detected request_id=%s files=%s", request_id, ",".join(changed_files))

        answer, _ = _extract_final_response(events)
        execution_spec = _extract_execution_spec(answer)
        if execution_spec is not None:
            log.info(
                "planner skill execution started request_id=%s thread_id=%s skill_name=%s",
                request_id,
                thread_id,
                execution_spec.get("name", "-"),
            )
            try:
                result = await asyncio.to_thread(_generate_planner_skill, execution_spec, thread_id)
            except FileExistsError as exc:
                log.info(
                    "planner skill already exists request_id=%s thread_id=%s path=%s",
                    request_id,
                    thread_id,
                    exc,
                )
                answer = f"{exc}\n如需替换它，请回复“覆盖生成”。"
            except Exception:
                log.exception(
                    "planner skill execution failed request_id=%s thread_id=%s",
                    request_id,
                    thread_id,
                )
                raise
            else:
                followup = _skill_followup_prompt(result)
                if followup:
                    log.info("planner skill requested followup request_id=%s", request_id)
                    answer = await self._reply_with_skill_context(followup, thread_id, user_id)
                    retry_spec = _extract_execution_spec(answer)
                    if retry_spec is not None:
                        result = await asyncio.to_thread(_generate_planner_skill, retry_spec, thread_id)
                        retry_followup = _skill_followup_prompt(result)
                        answer = retry_followup or _format_execution_result(result)
                else:
                    answer = _format_execution_result(result)
                log.info(
                    "planner skill execution finished request_id=%s skill_dir=%s",
                    request_id,
                    result.get("skill_dir", "-"),
                )

        if not answer:
            answer = "未收到可执行的 skill 规格，请重新确认生成请求。"
        # PlannerEngine intentionally does not persist planner chats.
        # save_message(user_id, thread_id, "assistant", answer)
        log.info("planner request finished request_id=%s answer_chars=%s", request_id, len(answer))
        return answer

    async def stream_chat(
        self,
        message: str,
        thread_id: str = "default",
        user_id: str = "default_user",
        attachments: list[Any] | None = None,
        request_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        request_id = request_id or "-"
        input_message, workspace, before_outputs = self._prepare_request(
            message, thread_id, user_id, request_id, attachments
        )
        agent = self._require_agent()
        started = time.time()
        latest_answer = ""
        latest_reasoning = ""
        token_usage = None
        update_events: list[Any] = []
        event_count = 0

        yield {
            "type": "status",
            "stage": "started",
            "request_id": request_id,
            "thread_id": thread_id,
            "user_id": user_id,
        }

        async for stream_part in agent.astream(
            input_message,
            config=self._config(thread_id, user_id),
            stream_mode=["messages", "updates"],
        ):
            mode, payload = _split_stream_part(stream_part)
            if mode == "updates":
                update_events.append(payload)
                event_count += 1
                summary = _summarize_event(payload)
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

            if mode != "messages" or not isinstance(payload, tuple) or len(payload) != 2:
                continue

            response, metadata = payload
            if not _is_ai_message(response):
                continue

            response_metadata = getattr(response, "response_metadata", None) or {}
            token_usage = response_metadata.get("token_usage") or token_usage

            reasoning_delta, latest_reasoning = _merge_text_delta(
                latest_reasoning,
                _extract_reasoning_text(response),
            )
            if reasoning_delta:
                yield {
                    "type": "reasoning_delta",
                    "request_id": request_id,
                    "delta": reasoning_delta,
                    "content": latest_reasoning,
                    "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                }

            if getattr(response, "tool_call_chunks", None) or getattr(response, "tool_calls", None):
                continue

            answer_delta, latest_answer = _merge_text_delta(
                latest_answer,
                _message_content_text(getattr(response, "content", "")),
            )
            if answer_delta and PLANNER_EXECUTE_SPEC_MARKER not in latest_answer:
                yield {
                    "type": "message_delta",
                    "request_id": request_id,
                    "delta": answer_delta,
                    "content": latest_answer,
                    "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
                }

        if not latest_answer and update_events:
            latest_answer, fallback_usage = _extract_final_response(update_events)
            token_usage = token_usage or fallback_usage

        execution_spec = _extract_execution_spec(latest_answer)
        if execution_spec is not None:
            yield {
                "type": "status",
                "stage": "executing_skill",
                "request_id": request_id,
                "thread_id": thread_id,
                "user_id": user_id,
            }
            try:
                result = await asyncio.to_thread(_generate_planner_skill, execution_spec, thread_id)
            except FileExistsError as exc:
                latest_answer = f"{exc}\n如需替换它，请回复“覆盖生成”。"
            else:
                followup = _skill_followup_prompt(result)
                if followup:
                    yield {
                        "type": "status",
                        "stage": "following_up",
                        "request_id": request_id,
                        "thread_id": thread_id,
                        "user_id": user_id,
                    }
                    latest_answer = await self._reply_with_skill_context(followup, thread_id, user_id)
                    retry_spec = _extract_execution_spec(latest_answer)
                    if retry_spec is not None:
                        result = await asyncio.to_thread(_generate_planner_skill, retry_spec, thread_id)
                        retry_followup = _skill_followup_prompt(result)
                        latest_answer = retry_followup or _format_execution_result(result)
                else:
                    latest_answer = _format_execution_result(result)
        elif not latest_answer:
            latest_answer = "未收到可执行的 skill 规格，请重新确认生成请求。"

        changed_files = workspace.detect_changed_downloadables(before_outputs)
        if changed_files:
            log.info("planner artifacts detected request_id=%s files=%s", request_id, ",".join(changed_files))
            yield {
                "type": "artifact",
                "request_id": request_id,
                "files": changed_files,
            }

        # PlannerEngine intentionally does not persist planner chats.
        # save_message(user_id, thread_id, "assistant", latest_answer)
        yield {
            "type": "done",
            "request_id": request_id,
            "content": latest_answer,
            "token_usage": token_usage,
        }
        log.info(
            "planner stream finished request_id=%s answer_chars=%s latency=%.2fs",
            request_id,
            len(latest_answer),
            time.time() - started,
        )

    async def shutdown(self) -> None:
        self.agent = None
        self.initialized = False
        log.info("Planner Runtime shutdown complete")
