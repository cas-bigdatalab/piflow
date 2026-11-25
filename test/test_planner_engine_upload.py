from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import pytest

from runtime.planner_engine import (
    PLANNER_EXECUTE_SPEC_MARKER,
    PlannerEngine,
    _assert_planner_sources_allowed,
    save_planner_attachment,
)


class TemporaryWorkspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.temp = root / "temp"

    def _relative(self, path: str) -> str:
        relative = path.strip().lstrip("/")
        if not relative or ".." in Path(relative).parts:
            raise ValueError("unsafe workspace path")
        return relative

    def ensure_workspace(self) -> None:
        self.temp.mkdir(parents=True, exist_ok=True)

    def resolve_virtual_path(self, virtual_path: str) -> Path:
        resolved = (self.root / self._relative(virtual_path)).resolve()
        resolved.relative_to(self.root.resolve())
        return resolved

    def snapshot_downloadables(self) -> dict[str, tuple[int, int]]:
        return {}

    def detect_changed_downloadables(self, before: dict[str, tuple[int, int]]) -> list[str]:
        assert before == {}
        return []


class UploadedFileReadingPlannerAgent:
    """Simulates the planner agent reading the attachment path it receives."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root
        self.received_content = ""

    async def astream(self, input_message, config=None, stream_mode=None):  # noqa: ANN001
        self.received_content = input_message["messages"][0]["content"]
        attachment_path = "/temp/planner/thread-1/upload.csv"
        assert attachment_path in self.received_content
        assert "read_file" in self.received_content

        file_path = self.workspace_root / attachment_path.lstrip("/")
        file_content = file_path.read_text(encoding="utf-8")
        answer = f"已读取上传文件：{file_content.strip()}"
        yield {
            "planner": {
                "messages": [
                    SimpleNamespace(
                        type="ai",
                        content=answer,
                        tool_calls=[],
                        response_metadata={},
                    )
                ]
            }
        }


@pytest.mark.asyncio
async def test_planner_agent_can_read_uploaded_file_without_chat_persistence(tmp_path: Path):
    workspace_root = tmp_path / "workspace"
    uploaded_file = workspace_root / "temp" / "planner" / "thread-1" / "upload.csv"
    uploaded_file.parent.mkdir(parents=True)
    uploaded_file.write_text("name,score\nAda,100\n", encoding="utf-8")

    agent = UploadedFileReadingPlannerAgent(workspace_root)
    engine = PlannerEngine()
    engine.agent = agent
    engine.initialized = True

    with patch("runtime.planner_engine.WorkspaceManager", return_value=TemporaryWorkspace(workspace_root)):
        answer = await engine.run(
            "请读取我上传的 CSV 文件内容。",
            thread_id="thread-1",
            user_id="alice",
            attachments=[{"path": "/temp/planner/thread-1/upload.csv", "name": "upload.csv"}],
            request_id="planner-upload-test",
        )

    assert answer == "已读取上传文件：name,score\nAda,100"
    assert "/temp/planner/thread-1/upload.csv" in agent.received_content
    assert "read_file" in agent.received_content


def test_save_planner_attachment_extracts_docx_sidecar(tmp_path: Path):
    import io

    from docx import Document

    workspace = TemporaryWorkspace(tmp_path)
    buffer = io.BytesIO()
    document = Document()
    document.add_paragraph("算子需求：清洗文本中的 URL")
    document.save(buffer)

    saved = save_planner_attachment(
        "thread-doc",
        "需求说明.docx",
        buffer.getvalue(),
        workspace=workspace,
    )

    assert saved["path"].startswith("/temp/planner/thread-doc/")
    assert saved["text_path"].endswith(".docx.txt")
    sidecar = workspace.resolve_virtual_path(saved["text_path"])
    assert "清洗文本中的 URL" in sidecar.read_text(encoding="utf-8")


def _make_zip(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_save_planner_attachment_extracts_zip_and_writes_manifest(tmp_path: Path):
    workspace = TemporaryWorkspace(tmp_path)
    saved = save_planner_attachment(
        "thread-zip",
        "demo.zip",
        _make_zip({
            "demo_skill/SKILL.md": "# Demo\n",
            "demo_skill/scripts/run_demo.py": "print('hi')\n",
            "__MACOSX/._SKILL.md": "junk",
            "demo_skill/.DS_Store": "junk",
        }),
        workspace=workspace,
    )

    assert saved["kind"] == "skill_archive"
    assert saved["python_entry_found"] is True

    package_root = workspace.resolve_virtual_path(saved["root_path"])
    assert (package_root / "SKILL.md").is_file()
    assert (package_root / "scripts" / "run_demo.py").is_file()
    assert not (package_root / "__MACOSX").exists()
    assert not (package_root / ".DS_Store").exists()

    manifest = json.loads((package_root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["python_entry_candidates"] == ["scripts/run_demo.py"]
    assert manifest["skill_markers"] == ["SKILL.md"]


def test_save_planner_attachment_accepts_skill_zip_without_wrapper_dir(tmp_path: Path):
    workspace = TemporaryWorkspace(tmp_path)
    saved = save_planner_attachment(
        "thread-zip",
        "flat.zip",
        _make_zip({
            "SKILL.md": "# Flat\n",
            "scripts/run_flat.py": "print('flat')\n",
            ".DS_Store": "junk",
        }),
        workspace=workspace,
    )

    assert saved["kind"] == "skill_archive"
    assert saved["python_entry_found"] is True
    package_root = workspace.resolve_virtual_path(saved["root_path"])
    assert package_root.name.endswith("_src")
    assert (package_root / "SKILL.md").is_file()
    manifest = json.loads((package_root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package_root"] == "."
    assert manifest["skill_markers"] == ["SKILL.md"]
    assert manifest["python_entry_candidates"] == ["scripts/run_flat.py"]


def test_save_planner_attachment_rejects_zip_slip(tmp_path: Path):
    workspace = TemporaryWorkspace(tmp_path)
    with pytest.raises(ValueError, match="unsafe archive member"):
        save_planner_attachment(
            "thread-zip",
            "bad.zip",
            _make_zip({"../evil.py": "print('bad')\n"}),
            workspace=workspace,
        )


def test_save_planner_attachment_rejects_multi_skill_zip(tmp_path: Path):
    workspace = TemporaryWorkspace(tmp_path)
    with pytest.raises(ValueError, match="一个压缩包只能包含一个 skill"):
        save_planner_attachment(
            "thread-zip",
            "multi.zip",
            _make_zip({
                "skill_a/SKILL.md": "# A\n",
                "skill_b/SKILL.md": "# B\n",
            }),
            workspace=workspace,
        )


def test_save_planner_attachment_marks_non_python_archive(tmp_path: Path):
    workspace = TemporaryWorkspace(tmp_path)
    saved = save_planner_attachment(
        "thread-zip",
        "shell-skill.zip",
        _make_zip({
            "shell_skill/SKILL.md": "# Shell\n",
            "shell_skill/run.sh": "echo hi\n",
        }),
        workspace=workspace,
    )

    assert saved["python_entry_found"] is False
    manifest = json.loads(
        (workspace.resolve_virtual_path(saved["manifest_path"])).read_text(encoding="utf-8")
    )
    assert manifest["non_python_notice"]


def test_planner_spec_sources_must_stay_in_upload_dir(tmp_path: Path):
    workspace = TemporaryWorkspace(tmp_path)
    workspace.ensure_workspace()
    outside = tmp_path / "outside.py"
    outside.write_text("print('outside')\n", encoding="utf-8")

    with pytest.raises(ValueError, match="outside the upload directory"):
        _assert_planner_sources_allowed(
            {"script": {"path": "scripts/run_x.py", "source": "outside.py"}},
            workspace=workspace,
        )

    allowed = workspace.temp / "planner" / "thread-zip" / "src" / "run_x.py"
    allowed.parent.mkdir(parents=True)
    allowed.write_text("print('ok')\n", encoding="utf-8")
    _assert_planner_sources_allowed(
        {"script": {"path": "scripts/run_x.py", "source": "/temp/planner/thread-zip/src/run_x.py"}},
        workspace=workspace,
    )


class ConfirmedPlannerAgent:
    async def astream(self, input_message, config=None, stream_mode=None):  # noqa: ANN001
        message = SimpleNamespace(
            type="ai",
            content=(
                f"{PLANNER_EXECUTE_SPEC_MARKER}\n"
                '{"name":"text-summarizer","description":"总结文本。",'
                '"input_params":[{"name":"input_text","type":"string",'
                '"required":true,"description":"待总结文本"}],'
                '"output_params":[{"name":"summary","type":"string",'
                '"description":"摘要文本"}]}'
            ),
            tool_calls=[],
            response_metadata={},
        )
        if stream_mode:
            yield "messages", (message, {"langgraph_node": "planner"})
            return
        yield {"planner": {"messages": [message]}}


@pytest.mark.asyncio
async def test_planner_executes_confirmed_skill_spec(tmp_path: Path):
    engine = PlannerEngine()
    engine.agent = ConfirmedPlannerAgent()
    engine.initialized = True
    generated = {
        "skill_dir": "skills/generated/text-summarizer",
        "skill_md": "skills/generated/text-summarizer/SKILL.md",
        "dag_skill_id": "generated-text-summarizer",
    }

    with patch("runtime.planner_engine.WorkspaceManager", return_value=TemporaryWorkspace(tmp_path)), patch(
        "runtime.planner_engine._generate_planner_skill", return_value=generated
    ) as generate:
        answer = await engine.run("直接进入", thread_id="thread-2", request_id="planner-execute-test")

    generate.assert_called_once()
    spec, thread_id = generate.call_args.args
    assert spec["name"] == "text-summarizer"
    assert thread_id == "thread-2"
    assert "Skill 已生成并注册。" in answer
    assert "skills/generated/text-summarizer" in answer


@pytest.mark.asyncio
async def test_planner_loads_skill_followup_as_llm_context(tmp_path: Path):
    class FollowupPlannerAgent:
        def __init__(self):
            self.calls = []

        async def astream(self, input_message, config=None, stream_mode=None):  # noqa: ANN001
            content = input_message["messages"][0]["content"]
            self.calls.append(content)
            answer = (
                "已根据冲突规则改为 xlsx-validate-private。"
                if len(self.calls) == 2
                else f'{PLANNER_EXECUTE_SPEC_MARKER}\n{{"name":"xlsx_validate","description":"validate"}}'
            )
            message = SimpleNamespace(type="ai", content=answer, tool_calls=[], response_metadata={})
            yield {"planner": {"messages": [message]}}

    engine = PlannerEngine()
    engine.agent = FollowupPlannerAgent()
    engine.initialized = True
    followup = "内部参考：`xlsx_validate` 名称不可用，请改名。"

    with patch("runtime.planner_engine.WorkspaceManager", return_value=TemporaryWorkspace(tmp_path)), patch(
        "runtime.planner_engine._generate_planner_skill", return_value={"followup_prompt": followup}
    ):
        answer = await engine.run("生成 xlsx 校验 skill", thread_id="thread-followup")

    assert answer == "已根据冲突规则改为 xlsx-validate-private。"
    assert followup in engine.agent.calls[1]
    assert "以下是工具执行后的参考上下文" in engine.agent.calls[1]


@pytest.mark.asyncio
async def test_planner_reports_existing_skill_without_crashing(tmp_path: Path):
    engine = PlannerEngine()
    engine.agent = ConfirmedPlannerAgent()
    engine.initialized = True

    with patch("runtime.planner_engine.WorkspaceManager", return_value=TemporaryWorkspace(tmp_path)), patch(
        "runtime.planner_engine._generate_planner_skill",
        side_effect=FileExistsError("skill already exists: skills/generated/text-summarizer"),
    ):
        answer = await engine.run("直接进入")

    assert "skill already exists" in answer
    assert "覆盖生成" in answer


@pytest.mark.asyncio
async def test_planner_stream_executes_confirmed_skill_spec(tmp_path: Path):
    engine = PlannerEngine()
    engine.agent = ConfirmedPlannerAgent()
    engine.initialized = True
    generated = {
        "skill_dir": "skills/generated/text-summarizer",
        "skill_md": "skills/generated/text-summarizer/SKILL.md",
        "dag_skill_id": "generated-text-summarizer",
    }

    with patch("runtime.planner_engine.WorkspaceManager", return_value=TemporaryWorkspace(tmp_path)), patch(
        "runtime.planner_engine._generate_planner_skill", return_value=generated
    ):
        events = [event async for event in engine.stream_chat("直接进入", thread_id="thread-3")]

    assert any(event.get("stage") == "executing_skill" for event in events)
    assert events[-1]["content"].startswith("Skill 已生成并注册。")


@pytest.mark.asyncio
async def test_planner_returns_visible_error_for_empty_model_response(tmp_path: Path):
    class EmptyPlannerAgent:
        async def astream(self, input_message, config=None, stream_mode=None):  # noqa: ANN001
            yield {"planner": {"messages": []}}

    engine = PlannerEngine()
    engine.agent = EmptyPlannerAgent()
    engine.initialized = True

    with patch("runtime.planner_engine.WorkspaceManager", return_value=TemporaryWorkspace(tmp_path)):
        answer = await engine.run("直接进入")

    assert answer == "未收到可执行的 skill 规格，请重新确认生成请求。"
