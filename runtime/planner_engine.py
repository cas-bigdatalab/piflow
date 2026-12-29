import asyncio
import importlib.util
import json
import logging
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import time
from typing import Any, AsyncIterator
import uuid
import zipfile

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
_PLANNER_HEARTBEAT_SECONDS = 15.0
_PENDING_SPEC_FILENAME = "pending_spec.json"
_RETRY_KEYWORDS = ("继续尝试", "继续生成", "重新生成", "重试", "再试", "覆盖生成", "retry")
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


def _planner_source_candidates(raw: str, workspace: WorkspaceManager) -> list[Path]:
    path = Path(str(raw).strip())
    if not path.name:
        return []
    if path.is_absolute():
        return [path, workspace.root / str(raw).lstrip("/\\")]
    return [workspace.root / path, Path.cwd() / path]


def _assert_planner_sources_allowed(
    spec: dict[str, Any],
    workspace: WorkspaceManager | None = None,
) -> None:
    """Only allow spec sources under this session's planner upload directory."""
    workspace = workspace or WorkspaceManager()
    allowed_root = (workspace.temp / "planner").resolve()

    sources: list[str] = []
    icon = spec.get("icon")
    if isinstance(icon, str) and icon.strip():
        sources.append(icon)
    for key in ("script", "scripts", "references", "assets"):
        value = spec.get(key)
        items = [value] if isinstance(value, dict) else value if isinstance(value, list) else []
        for item in items:
            if isinstance(item, dict) and item.get("source"):
                sources.append(str(item["source"]))

    for raw in sources:
        resolved = None
        for candidate in _planner_source_candidates(raw, workspace):
            if candidate.exists():
                resolved = candidate.resolve()
                break
        if resolved is None:
            continue
        try:
            resolved.relative_to(allowed_root)
        except ValueError as exc:
            raise ValueError(f"planner spec source is outside the upload directory: {raw}") from exc


def _generate_planner_skill(spec: dict[str, Any], thread_id: str, user_id: str | None = None) -> dict[str, Any]:
    if not _PLANNER_SKILL_SCRIPT.is_file():
        raise FileNotFoundError(f"planner skill entrypoint not found: {_PLANNER_SKILL_SCRIPT}")

    _assert_planner_sources_allowed(spec)
    module_spec = importlib.util.spec_from_file_location("piflow_planner_skill", _PLANNER_SKILL_SCRIPT)
    if module_spec is None or module_spec.loader is None:
        raise RuntimeError("unable to load planner skill entrypoint")

    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    output_root = module.resolve_output_root(str(spec.get("output_root") or module.DEFAULT_OUTPUT_ROOT))
    return module.generate(spec, output_root, bool(spec.get("overwrite", False)), thread_id, user_id)


def _marker_safe_length(text: str) -> int:
    """Length of text that can be streamed without leaking a partial execute marker."""
    limit = min(len(text), len(PLANNER_EXECUTE_SPEC_MARKER) - 1)
    for size in range(limit, 0, -1):
        if PLANNER_EXECUTE_SPEC_MARKER.startswith(text[-size:]):
            return len(text) - size
    return len(text)


def _format_execution_result(result: dict[str, Any]) -> str:
    usage = result.get("usage") or {}
    name = str(usage.get("name") or "")
    name_zh = str(usage.get("name_zh") or name or "新算子")
    lines = [f"算子「{name_zh}」已生成并注册到算子库。"]

    lines.extend([
        "",
        "使用方式：",
        f"- 在「智能加工」的工作流编排画板中搜索「{name_zh}」并拖入节点，按参数面板填写输入、连接上下游后运行。",
        "- 也可以在「算子库」中查看该算子的参数说明与产出说明。",
        "- 运行结束后，在任务的运行结果中查看或下载算子产出的文件。",
    ])

    input_params = usage.get("input_params") or []
    if input_params:
        lines.extend(["", "输入参数："])
        for param in input_params:
            label = param.get("name_zh") or param.get("name", "")
            required = "必填" if param.get("required") else "可选"
            default = param.get("default")
            default_text = f"，默认 {default}" if default not in (None, "") else ""
            lines.append(
                f"- {label}（{param.get('name', '')}，{required}{default_text}）：{param.get('description', '')}"
            )

    output_params = usage.get("output_params") or []
    if output_params:
        lines.extend(["", "输出参数："])
        for param in output_params:
            label = param.get("name_zh") or param.get("name", "")
            lines.append(f"- {label}（{param.get('name', '')}）：{param.get('description', '')}")

    required_software = usage.get("required_software")
    if required_software:
        lines.extend([
            "",
            f"运行环境：由平台已配置的 `{required_software}` 执行器提供；平台未配置该执行器时，算子会保留已生成的准备文件，并提示计算未启动。",
        ])

    lines.extend([
        "",
        "技术信息：",
        f"- 英文名：{name or '未返回'}",
        f"- 算子 ID：{result.get('dag_skill_id') or '未返回'}",
    ])
    return "\n".join(lines)


def _skill_followup_prompt(result: dict[str, Any]) -> str:
    prompt = result.get("followup_prompt")
    return prompt.strip() if isinstance(prompt, str) else ""


class PlannerGenerationError(RuntimeError):
    """Structured generation failure that the SSE layer can render."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SKILL_GENERATION_FAILED",
        stage: str = "executing_skill",
        retryable: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.retryable = retryable
        self.detail = detail or {}

    def to_event(self, request_id: str, thread_id: str) -> dict[str, Any]:
        return {
            "type": "error",
            "request_id": request_id,
            "thread_id": thread_id,
            "code": self.code,
            "stage": self.stage,
            "retryable": self.retryable,
            "message": str(self),
            "detail": self.detail,
        }


def _generation_error(
    exc: Exception,
    *,
    repair_error: Exception | None = None,
    retry_error: Exception | None = None,
) -> PlannerGenerationError:
    detail: dict[str, Any] = {"error": str(exc)}
    if repair_error is not None:
        detail["repair_error"] = str(repair_error)
    if retry_error is not None:
        detail["retry_error"] = str(retry_error)
    if isinstance(exc, ValueError):
        return PlannerGenerationError(
            f"算子规格未通过平台校验：{exc}",
            code="SKILL_SPEC_INVALID",
            retryable=True,
            detail=detail,
        )
    return PlannerGenerationError(
        f"算子生成失败：{exc}",
        code="SKILL_GENERATION_FAILED",
        retryable=True,
        detail=detail,
    )


def _discard_task_result(task: "asyncio.Task") -> None:
    if not task.cancelled():
        task.exception()


async def _iterate_with_heartbeat(iterator, request_id: str, stage: str):
    """Forward an async iterator, emitting a status event when it stays silent."""
    pending = asyncio.ensure_future(anext(iterator))
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=_PLANNER_HEARTBEAT_SECONDS)
            if not done:
                yield {"type": "status", "stage": stage, "request_id": request_id, "heartbeat": True}
                continue
            try:
                item = pending.result()
            except StopAsyncIteration:
                return
            pending = asyncio.ensure_future(anext(iterator))
            yield item
    finally:
        if not pending.done():
            pending.cancel()


async def _pump_task(task: "asyncio.Task", request_id: str, stage: str, holder: dict[str, Any]):
    """Await a task while emitting heartbeat status events; store its result."""
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=_PLANNER_HEARTBEAT_SECONDS)
            if done:
                holder["result"] = task.result()
                return
            yield {"type": "status", "stage": stage, "request_id": request_id, "heartbeat": True}
    finally:
        if not task.done():
            task.add_done_callback(_discard_task_result)


def _is_retry_message(message: str) -> bool:
    text = (message or "").strip().lower()
    if not text or len(text) > 30:
        return False
    return any(keyword in text for keyword in _RETRY_KEYWORDS)


def _pending_spec_path(thread_id: str) -> Path:
    workspace = WorkspaceManager()
    workspace.ensure_workspace()
    return (workspace.temp / "planner" / _safe_thread_dir_name(thread_id) / _PENDING_SPEC_FILENAME).resolve()


def _save_pending_spec(thread_id: str, spec: dict[str, Any]) -> None:
    try:
        path = _pending_spec_path(thread_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"thread_id": thread_id, "saved_at": time.time(), "spec": spec}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        log.warning("planner pending spec save failed thread_id=%s", thread_id, exc_info=True)


def _load_pending_spec(thread_id: str) -> dict[str, Any] | None:
    try:
        path = _pending_spec_path(thread_id)
        if not path.is_file():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("spec"), dict):
        return None
    saved_at = payload.get("saved_at")
    if isinstance(saved_at, (int, float)) and time.time() - saved_at > _PLANNER_UPLOAD_TTL_SECONDS:
        _clear_pending_spec(thread_id)
        return None
    return payload["spec"]


def _clear_pending_spec(thread_id: str) -> None:
    try:
        _pending_spec_path(thread_id).unlink(missing_ok=True)
    except OSError:
        pass


def _repair_prompt(error: Exception) -> str:
    return (
        "刚才输出的算子规格未通过平台校验，生成已中止：\n"
        f"- 错误：{error}\n"
        "请只做最小修正：input_params 中的每个参数都必须在 command_template 中同时出现 "
        "`--<name>` 与 `{<name>}`，并与入口脚本 argparse 保持一致；参数名不要混用大小写风格。\n"
        "不要解释，也不要输出 Markdown。只输出 __PIFLOW_PLANNER_EXECUTE_SPEC__ 后接完整、可解析的 JSON spec。"
    )



_PLANNER_UPLOAD_TTL_SECONDS = 24 * 60 * 60
_MAX_PLANNER_ATTACHMENT_BYTES = 20 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 1000
_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_MAX_ARCHIVE_DEPTH = 10
_ARCHIVE_JUNK_PARTS = {"__MACOSX"}
_ARCHIVE_JUNK_NAMES = {".DS_Store", "Thumbs.db"}
_ARCHIVE_TEXT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".rst",
    ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".sh", ".ps1",
    ".sql", ".html", ".htm", ".xml", ".csv", ".tsv",
}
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


def _decode_zip_member_name(info: zipfile.ZipInfo) -> str:
    """Recover UTF-8/GBK names that zipfile decoded as cp437."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return name


def _safe_archive_member_path(name: str) -> PurePosixPath | None:
    normalized = name.replace("\\", "/").strip()
    if not normalized:
        return None

    path = PurePosixPath(normalized)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe archive member: {name}")
    if path.parts and ":" in path.parts[0]:
        raise ValueError(f"unsafe archive member: {name}")
    if any(part in _ARCHIVE_JUNK_PARTS for part in path.parts):
        return None
    if path.name in _ARCHIVE_JUNK_NAMES:
        return None
    if len(path.parts) > _MAX_ARCHIVE_DEPTH:
        raise ValueError(f"archive member is too deep: {name}")
    if path.suffix.lower() == ".zip":
        raise ValueError("nested zip archives are not supported")
    return path


def _extract_skill_archive(zip_path: Path, extraction_dir: Path) -> list[str]:
    extraction_root = extraction_dir.resolve()
    extracted: list[str] = []
    total_bytes = 0

    try:
        archive = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid zip archive: {exc}") from exc

    with archive:
        if len(archive.infolist()) > _MAX_ARCHIVE_ENTRIES:
            raise ValueError(f"zip archive exceeds {_MAX_ARCHIVE_ENTRIES} entries")

        for info in archive.infolist():
            if info.is_dir():
                continue
            if info.flag_bits & 0x1:
                raise ValueError("encrypted zip archives are not supported")

            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ValueError(f"symlinks are not supported: {info.filename}")

            relative = _safe_archive_member_path(_decode_zip_member_name(info))
            if relative is None:
                continue

            destination = (extraction_root / Path(*relative.parts)).resolve()
            try:
                destination.relative_to(extraction_root)
            except ValueError as exc:
                raise ValueError(f"unsafe archive member: {info.filename}") from exc

            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, destination.open("wb") as target:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > _MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                        raise ValueError("zip archive expands beyond the 100MB limit")
                    target.write(chunk)

            extracted.append(relative.as_posix())

    if not extracted:
        raise ValueError("zip archive contains no extractable files")
    return extracted


def _build_archive_manifest(extraction_dir: Path, extracted: list[str]) -> tuple[Path, dict[str, Any]]:
    paths = [PurePosixPath(item) for item in extracted]
    top_levels = {item.parts[0] for item in paths}
    top_files = [item for item in paths if len(item.parts) == 1]

    wrapper = ""
    if len(top_levels) == 1 and not top_files:
        wrapper = next(iter(top_levels))
        package_root = extraction_dir / wrapper
    else:
        package_root = extraction_dir

    def root_relative(item: PurePosixPath) -> str:
        if wrapper and item.parts and item.parts[0] == wrapper:
            return PurePosixPath(*item.parts[1:]).as_posix()
        return item.as_posix()

    relative_paths = [PurePosixPath(root_relative(item)) for item in paths]
    marker_paths = [item for item in relative_paths if item.name in {"SKILL.md", "skill.json"}]
    marker_roots = {item.parent.as_posix() for item in marker_paths}
    if len(marker_roots) > 1:
        raise ValueError("一个压缩包只能包含一个 skill，请拆分后分别上传")

    files = []
    for item in relative_paths:
        file_path = package_root / Path(*item.parts)
        files.append({
            "path": item.as_posix(),
            "size": file_path.stat().st_size,
            "text": item.suffix.lower() in _ARCHIVE_TEXT_SUFFIXES,
        })

    python_entries = sorted(item.as_posix() for item in relative_paths if item.suffix.lower() == ".py")
    manifest = {
        "kind": "skill_archive",
        "package_root": package_root.name if package_root != extraction_dir else ".",
        "file_count": len(files),
        "files": files,
        "skill_markers": sorted(item.as_posix() for item in marker_paths),
        "python_entry_candidates": python_entries,
        "python_entry_found": bool(python_entries),
        "language_hint": "python" if python_entries else "unknown",
        "non_python_notice": "" if python_entries else "未发现 Python 入口，需要人工适配",
    }
    manifest_path = package_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return package_root, manifest


def save_planner_attachment(
    thread_id: str,
    filename: str,
    content: bytes,
    workspace: WorkspaceManager | None = None,
) -> dict[str, Any]:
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

    upload_prefix = _planner_upload_prefix(workspace)
    virtual_path = f"{upload_prefix}{thread_dir.name}/{stored_name}"
    attachment_id = stored_name.split("_", 1)[0]

    if destination.suffix.lower() == ".zip":
        extraction_dir = (thread_dir / f"{destination.stem}_src").resolve()
        extraction_dir.relative_to(temp_root)
        try:
            extracted = _extract_skill_archive(destination, extraction_dir)
            package_root, manifest = _build_archive_manifest(extraction_dir, extracted)
        except Exception:
            shutil.rmtree(extraction_dir, ignore_errors=True)
            destination.unlink(missing_ok=True)
            raise
        if package_root == extraction_dir:
            root_path = f"{upload_prefix}{thread_dir.name}/{extraction_dir.name}"
        else:
            root_path = f"{upload_prefix}{thread_dir.name}/{extraction_dir.name}/{package_root.name}"
        return {
            "id": attachment_id,
            "kind": "skill_archive",
            "name": safe_name,
            "path": virtual_path,
            "text_path": "",
            "root_path": root_path,
            "manifest_path": f"{root_path}/manifest.json",
            "python_entry_found": bool(manifest["python_entry_found"]),
        }

    text_path = ""
    if destination.suffix.lower() in {".docx", ".pdf"}:
        extracted = _extract_document_text(destination)
        if extracted and extracted.strip():
            sidecar = destination.with_name(f"{destination.name}.txt")
            sidecar.write_text(extracted, encoding="utf-8")
            text_path = f"{upload_prefix}{thread_dir.name}/{sidecar.name}"

    return {
        "id": attachment_id,
        "kind": "file",
        "name": safe_name,
        "path": virtual_path,
        "text_path": text_path,
    }


def _normalize_planner_attachments(
    attachments: list[Any] | None,
    workspace: WorkspaceManager,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    upload_prefix = _planner_upload_prefix(workspace)
    for item in attachments or []:
        if isinstance(item, str):
            path, text_path, name = item.strip(), "", ""
            kind, root_path, manifest_path, python_entry_found = "", "", "", None
        elif isinstance(item, dict):
            path = str(item.get("path") or "").strip()
            text_path = str(item.get("text_path") or "").strip()
            name = str(item.get("name") or "").strip()
            kind = str(item.get("kind") or "").strip()
            root_path = str(item.get("root_path") or "").strip()
            manifest_path = str(item.get("manifest_path") or "").strip()
            python_entry_found = item.get("python_entry_found")
        else:
            continue

        if not path.startswith(upload_prefix):
            continue
        try:
            workspace.resolve_virtual_path(path)
        except ValueError:
            continue

        def _valid_extra(raw: str) -> str:
            if not raw or not raw.startswith(upload_prefix):
                return ""
            try:
                workspace.resolve_virtual_path(raw)
            except ValueError:
                return ""
            return raw

        text_path = _valid_extra(text_path)
        root_path = _valid_extra(root_path)
        manifest_path = _valid_extra(manifest_path)
        is_archive = kind == "skill_archive" or (bool(root_path) and bool(manifest_path))

        normalized.append({
            "kind": "skill_archive" if is_archive else "file",
            "path": path,
            "text_path": "" if is_archive else text_path,
            "name": name or Path(path).name,
            "root_path": root_path if is_archive else "",
            "manifest_path": manifest_path if is_archive else "",
            "python_entry_found": python_entry_found if is_archive else None,
        })
    return normalized


def _build_planner_attachment_context(attachments: list[dict[str, Any]]) -> str:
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
        if item["kind"] == "skill_archive":
            lines.append(
                f'\n## 附件 {index}：{item["name"]}（skill 压缩包）\n'
                f'- 压缩包：{item["path"]}\n'
                f'- 解压目录：{item["root_path"]}\n'
                f'- 清单：{item["manifest_path"]}\n'
                "- 读取顺序：先读 manifest.json，再读 SKILL.md、README 和入口脚本。\n"
                "- 一个压缩包只处理一个 skill；如果发现多个 skill，提示用户拆分后重新上传。\n"
                "- 非 Python 入口或信息不足时，明确提示“需人工适配”，不要臆造实现。\n"
                "- 先输出评估结果与字段映射，等用户确认后再生成，评估阶段不要写任何文件。"
            )
            if item["python_entry_found"] is False:
                lines.append("- 清单显示未发现 Python 入口，需要人工适配。")
            continue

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

    _HISTORY_KEEP_MESSAGES = 10

    async def _compact_thread_history(self, thread_id: str, user_id: str, request_id: str) -> None:
        """Drop tool-call messages from the checkpoint so later turns stay small.

        Only each earlier turn's user text and final answer matter to the planner;
        keeping read_file results makes every later model call slower.
        """
        agent = self._require_agent()
        config = self._config(thread_id, user_id)
        try:
            state = await agent.aget_state(config)
            messages = list((getattr(state, "values", None) or {}).get("messages") or [])
        except Exception:
            log.warning("planner history inspection failed request_id=%s", request_id, exc_info=True)
            return
        if not messages:
            return

        stale = [
            message
            for message in messages
            if getattr(message, "type", None) == "tool"
            or (getattr(message, "type", None) == "ai" and getattr(message, "tool_calls", None))
        ]
        stale_ids = {id(message) for message in stale}
        kept = [message for message in messages if id(message) not in stale_ids]
        overflow = kept[: max(len(kept) - self._HISTORY_KEEP_MESSAGES, 0)]

        remove_ids = [getattr(message, "id", None) for message in [*stale, *overflow]]
        remove_ids = [message_id for message_id in remove_ids if message_id]
        if not remove_ids:
            return

        from langchain_core.messages import RemoveMessage

        try:
            await agent.aupdate_state(
                config,
                {"messages": [RemoveMessage(id=message_id) for message_id in remove_ids]},
            )
        except Exception:
            log.warning("planner history compaction failed request_id=%s", request_id, exc_info=True)
            return
        log.info("planner history compacted request_id=%s removed=%s", request_id, len(remove_ids))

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

    async def _stream_execute_spec(
        self,
        spec: dict[str, Any],
        thread_id: str,
        user_id: str,
        request_id: str,
        holder: dict[str, Any],
        *,
        allow_repair: bool = True,
        overwrite: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        """Generate a skill from a confirmed spec while emitting status events.

        The final answer is written to ``holder["answer"]``. Failures raise
        ``PlannerGenerationError`` so callers can emit a structured error event.
        """
        if overwrite:
            spec = {**spec, "overwrite": True}
        # Persist before generating so an interrupted request can be retried
        # without depending on the model still remembering its draft.
        _save_pending_spec(thread_id, spec)
        log.info(
            "planner skill execution started request_id=%s thread_id=%s skill_name=%s",
            request_id,
            thread_id,
            spec.get("name", "-"),
        )

        result_holder: dict[str, Any] = {}
        try:
            task = asyncio.create_task(asyncio.to_thread(_generate_planner_skill, spec, thread_id, user_id))
            async for event in _pump_task(task, request_id, "executing_skill", result_holder):
                yield event
            result = result_holder["result"]
        except FileExistsError as exc:
            log.info(
                "planner skill already exists request_id=%s thread_id=%s path=%s",
                request_id,
                thread_id,
                exc,
            )
            holder["answer"] = f"{exc}\n如需替换它，请回复“覆盖生成”。"
            return
        except Exception as exc:
            log.warning(
                "planner skill execution failed request_id=%s thread_id=%s",
                request_id,
                thread_id,
                exc_info=True,
            )
            if not allow_repair:
                raise _generation_error(exc) from exc

            yield {
                "type": "status",
                "stage": "repairing_spec",
                "request_id": request_id,
                "thread_id": thread_id,
            }
            repair_holder: dict[str, Any] = {}
            try:
                repair_task = asyncio.create_task(
                    self._reply_with_skill_context(_repair_prompt(exc), thread_id, user_id)
                )
                async for event in _pump_task(repair_task, request_id, "repairing_spec", repair_holder):
                    yield event
                repaired_spec = _extract_execution_spec(repair_holder["result"])
            except Exception as repair_exc:
                raise _generation_error(exc, repair_error=repair_exc) from repair_exc
            if repaired_spec is None:
                raise _generation_error(exc)

            _save_pending_spec(thread_id, repaired_spec)
            retry_holder: dict[str, Any] = {}
            try:
                retry_task = asyncio.create_task(
                    asyncio.to_thread(_generate_planner_skill, repaired_spec, thread_id, user_id)
                )
                async for event in _pump_task(retry_task, request_id, "executing_skill", retry_holder):
                    yield event
                result = retry_holder["result"]
            except Exception as retry_exc:
                raise _generation_error(exc, retry_error=retry_exc) from retry_exc

        followup = _skill_followup_prompt(result)
        if followup:
            yield {
                "type": "status",
                "stage": "following_up",
                "request_id": request_id,
                "thread_id": thread_id,
            }
            followup_holder: dict[str, Any] = {}
            followup_task = asyncio.create_task(
                self._reply_with_skill_context(followup, thread_id, user_id)
            )
            async for event in _pump_task(followup_task, request_id, "following_up", followup_holder):
                yield event
            answer = followup_holder["result"]
            retry_spec = _extract_execution_spec(answer)
            if retry_spec is not None:
                _save_pending_spec(thread_id, retry_spec)
                retry_holder = {}
                retry_task = asyncio.create_task(
                    asyncio.to_thread(_generate_planner_skill, retry_spec, thread_id, user_id)
                )
                async for event in _pump_task(retry_task, request_id, "executing_skill", retry_holder):
                    yield event
                result = retry_holder["result"]
                holder["answer"] = _skill_followup_prompt(result) or _format_execution_result(result)
            else:
                holder["answer"] = answer
        else:
            holder["answer"] = _format_execution_result(result)

        if result.get("skill_dir"):
            _clear_pending_spec(thread_id)
        log.info(
            "planner skill execution finished request_id=%s skill_dir=%s",
            request_id,
            result.get("skill_dir", "-"),
        )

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

        log.info("planner request started request_id=%s thread_id=%s user_id=%s", request_id, thread_id, user_id)

        holder: dict[str, Any] = {}
        retry_spec = _load_pending_spec(thread_id) if _is_retry_message(message) else None
        if retry_spec is not None:
            try:
                async for _ in self._stream_execute_spec(
                    retry_spec,
                    thread_id,
                    user_id,
                    request_id,
                    holder,
                    overwrite="覆盖" in message,
                ):
                    pass
            except PlannerGenerationError as exc:
                log.warning("planner retry failed request_id=%s", request_id, exc_info=True)
                raise RuntimeError(str(exc)) from exc
            answer = holder.get("answer") or "未能重新生成该算子，请稍后重试。"
            await self._compact_thread_history(thread_id, user_id, request_id)
            return answer

        events: list[Any] = []
        agent = self._require_agent()
        async for event in agent.astream(input_message, config=self._config(thread_id, user_id)):
            events.append(event)

        changed_files = workspace.detect_changed_downloadables(before_outputs)
        if changed_files:
            log.info("planner artifacts detected request_id=%s files=%s", request_id, ",".join(changed_files))

        answer, _ = _extract_final_response(events)
        execution_spec = _extract_execution_spec(answer)
        if execution_spec is not None:
            try:
                async for _ in self._stream_execute_spec(
                    execution_spec,
                    thread_id,
                    user_id,
                    request_id,
                    holder,
                ):
                    pass
                answer = holder.get("answer") or answer
            except PlannerGenerationError as exc:
                log.warning("planner skill execution failed request_id=%s", request_id, exc_info=True)
                raise RuntimeError(str(exc)) from exc

        if not answer:
            answer = "未收到可执行的 skill 规格，请重新确认生成请求。"
        await self._compact_thread_history(thread_id, user_id, request_id)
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
        emitted_answer = ""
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

        # A short retry message reuses the last confirmed spec instead of asking
        # the model to remember it from (possibly compacted) chat history.
        retry_spec = _load_pending_spec(thread_id) if _is_retry_message(message) else None
        if retry_spec is not None:
            log.info("planner retry with pending spec request_id=%s thread_id=%s", request_id, thread_id)
            yield {
                "type": "status",
                "stage": "executing_skill",
                "request_id": request_id,
                "thread_id": thread_id,
            }
            holder: dict[str, Any] = {}
            error_event: dict[str, Any] | None = None
            try:
                async for event in self._stream_execute_spec(
                    retry_spec,
                    thread_id,
                    user_id,
                    request_id,
                    holder,
                    overwrite="覆盖" in message,
                ):
                    yield event
            except PlannerGenerationError as exc:
                log.warning("planner retry failed request_id=%s", request_id, exc_info=True)
                error_event = exc.to_event(request_id, thread_id)
            latest_answer = holder.get("answer", "")
            if error_event is not None:
                yield error_event
            elif not latest_answer:
                latest_answer = "未能重新生成该算子，请稍后重试。"
            changed_files = workspace.detect_changed_downloadables(before_outputs)
            if changed_files:
                yield {
                    "type": "artifact",
                    "request_id": request_id,
                    "files": changed_files,
                }
            await self._compact_thread_history(thread_id, user_id, request_id)
            yield {
                "type": "done",
                "request_id": request_id,
                "content": "" if error_event is not None else latest_answer,
                "token_usage": None,
            }
            log.info(
                "planner stream finished request_id=%s answer_chars=%s latency=%.2fs",
                request_id,
                len(latest_answer),
                time.time() - started,
            )
            return

        async for stream_part in _iterate_with_heartbeat(
            agent.astream(
                input_message,
                config=self._config(thread_id, user_id),
                stream_mode=["messages", "updates"],
            ),
            request_id,
            "generating",
        ):
            if isinstance(stream_part, dict):
                if stream_part.get("type") == "status":
                    yield stream_part
                continue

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
            if not answer_delta or PLANNER_EXECUTE_SPEC_MARKER in latest_answer:
                continue

            # Withhold a trailing fragment that may grow into the execute marker,
            # so the control token never reaches the UI.
            safe_content = latest_answer[:_marker_safe_length(latest_answer)]
            visible_delta = safe_content[len(emitted_answer):]
            if not visible_delta:
                continue
            emitted_answer = safe_content
            yield {
                "type": "message_delta",
                "request_id": request_id,
                "delta": visible_delta,
                "content": safe_content,
                "node": metadata.get("langgraph_node") if isinstance(metadata, dict) else None,
            }

        if not latest_answer and update_events:
            latest_answer, fallback_usage = _extract_final_response(update_events)
            token_usage = token_usage or fallback_usage

        execution_spec = _extract_execution_spec(latest_answer)
        error_event: dict[str, Any] | None = None
        if execution_spec is not None:
            yield {
                "type": "status",
                "stage": "executing_skill",
                "request_id": request_id,
                "thread_id": thread_id,
                "user_id": user_id,
            }
            holder: dict[str, Any] = {}
            try:
                async for event in self._stream_execute_spec(
                    execution_spec,
                    thread_id,
                    user_id,
                    request_id,
                    holder,
                ):
                    yield event
                latest_answer = holder.get("answer") or latest_answer
            except PlannerGenerationError as exc:
                log.warning("planner skill execution failed request_id=%s", request_id, exc_info=True)
                error_event = exc.to_event(request_id, thread_id)
        elif not latest_answer:
            latest_answer = "未收到可执行的 skill 规格，请重新确认生成请求。"

        if error_event is not None:
            yield error_event
            await self._compact_thread_history(thread_id, user_id, request_id)
            yield {
                "type": "done",
                "request_id": request_id,
                "content": "",
                "token_usage": token_usage,
            }
            log.info(
                "planner stream failed request_id=%s latency=%.2fs",
                request_id,
                time.time() - started,
            )
            return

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
        await self._compact_thread_history(thread_id, user_id, request_id)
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
