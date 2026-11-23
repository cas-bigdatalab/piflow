from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import server


class FakeWorkspaceManager:
    def __init__(self, root: Path):
        self.root = root
        self.artifacts = self.root / "artifacts"
        self.outputs = self.root / "outputs"
        self.temp = self.root / "temp"
        self.logs = self.root / "logs"

    @staticmethod
    def _normalize_user_id(user_id: str) -> str:
        raw = (user_id or "").strip()
        if not raw:
            raise ValueError("user_id is required")
        if raw.startswith("/") or "\\" in raw:
            raise ValueError("user_id is invalid")
        parts = Path(raw).parts
        if len(parts) != 1 or parts[0] in {"", ".", ".."}:
            raise ValueError("user_id is invalid")
        return parts[0]

    def ensure_workspace(self):
        for path in (self.root, self.artifacts, self.outputs, self.temp, self.logs):
            path.mkdir(parents=True, exist_ok=True)

    def ensure_user_workspace(self, user_id: str):
        user_root = self.root / "users" / self._normalize_user_id(user_id)
        for path in (
            user_root,
            user_root / "artifacts",
            user_root / "outputs",
            user_root / "temp",
            user_root / "logs",
        ):
            path.mkdir(parents=True, exist_ok=True)

    def _normalize_user_relative_path(self, user_id: str, virtual_path: str) -> str:
        normalized_user_id = self._normalize_user_id(user_id)
        raw = (virtual_path or "").strip()
        if not raw:
            raise ValueError("workspace path is empty")

        prefix = f"/users/{normalized_user_id}"
        workspace_prefixes = ("/workspace/", "workspace/")
        if raw == prefix:
            raise ValueError("user workspace root path is not allowed")
        if raw.startswith(workspace_prefixes):
            workspace_relative = raw.removeprefix("/").removeprefix("workspace/").lstrip("/")
            if not workspace_relative:
                raise ValueError("workspace root path is not allowed")
            raw = "/" + workspace_relative
        elif raw.startswith(prefix + "/"):
            raw = raw[len(prefix):]
        elif raw.startswith("/users/"):
            parts = Path(raw.lstrip("/")).parts
            if len(parts) >= 2 and parts[1] != normalized_user_id:
                raise ValueError("path belongs to another user")
            if len(parts) >= 2 and parts[1] == normalized_user_id:
                raw = "/" + "/".join(parts[2:])
            else:
                raw = raw.lstrip("/")
        elif raw.startswith("/"):
            raw = raw.lstrip("/")

        relative = raw.lstrip("/")
        if not relative:
            raise ValueError("user workspace root path is not allowed")

        parts = Path(relative).parts
        if any(part in ("..", "") for part in parts):
            raise ValueError("user workspace path is invalid")

        return "/".join(parts)

    def resolve_user_virtual_path(self, user_id: str, virtual_path: str, create_parent: bool = False) -> Path:
        user_root = (self.root / "users" / self._normalize_user_id(user_id)).resolve()
        relative = self._normalize_user_relative_path(user_id, virtual_path)
        resolved = (user_root / relative).resolve()
        try:
            resolved.relative_to(user_root)
        except ValueError as exc:
            raise ValueError(f"path escapes user workspace: {virtual_path}") from exc
        if create_parent:
            resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    def to_user_relative_path(self, user_id: str, virtual_path: str) -> str:
        return "/" + self._normalize_user_relative_path(user_id, virtual_path)

    def resolve_virtual_path(self, virtual_path: str, create_parent: bool = False) -> Path:
        raw = (virtual_path or "").strip()
        if not raw:
            raise ValueError("workspace path is empty")

        if raw.startswith("/"):
            candidate = self.root / raw.lstrip("/")
        else:
            candidate = self.root / raw.lstrip("/")

        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.root.resolve())
        except ValueError as exc:
            raise ValueError(f"path escapes workspace: {virtual_path}") from exc

        if create_parent:
            resolved.parent.mkdir(parents=True, exist_ok=True)

        return resolved


@pytest.fixture
def client(tmp_path, monkeypatch):
    workspace_root = tmp_path / "workspace"

    def fake_workspace_manager():
        return FakeWorkspaceManager(workspace_root)

    monkeypatch.setattr(server, "WorkspaceManager", fake_workspace_manager)
    monkeypatch.setattr(
        server,
        "save_chat_file",
        lambda **kwargs: {
            "file_id": 1,
            "user_id": kwargs["user_id"],
            "thread_id": kwargs["thread_id"],
            "message_id": kwargs["message_id"],
            "virtual_path": kwargs["virtual_path"],
            "original_filename": kwargs["original_filename"],
        },
    )
    monkeypatch.setattr(
        server,
        "get_user_threads",
        lambda user_id: [{"thread_id": "chat_001", "title": "chat_001", "updated_at": "now"}],
    )

    original_startup = list(server.app.router.on_startup)
    server.app.router.on_startup.clear()

    with TestClient(server.app) as test_client:
        yield test_client, workspace_root

    server.app.router.on_startup[:] = original_startup


def test_upload_workspace_file_stores_relative_path_under_user_workspace(client):
    test_client, workspace_root = client

    response = test_client.post(
        "/workspace/upload",
        data={
            "user_id": "alice",
            "thread_id": "chat_001",
            "message_id": "12",
        },
        files={"file": ("report.csv", b"a,b\n1,2\n", "text/csv")},
    )

    assert response.status_code == 200
    assert response.json()["path"] == "/temp/chat_001/12_report.csv"
    assert response.json()["original_filename"] == "report.csv"
    assert response.json()["user_id"] == "alice"

    assert (workspace_root / "users" / "alice" / "temp" / "chat_001" / "12_report.csv").read_text(
        encoding="utf-8"
    ) == "a,b\n1,2\n"


def test_download_workspace_file_supports_user_relative_and_prefixed_paths(client):
    test_client, workspace_root = client
    download_file = workspace_root / "users" / "alice" / "outputs" / "result.csv"
    download_file.parent.mkdir(parents=True, exist_ok=True)
    download_file.write_text("id,value\n1,ok\n", encoding="utf-8")

    relative_response = test_client.get(
        "/workspace/download",
        params={"user_id": "alice", "path": "/outputs/result.csv"},
    )
    assert relative_response.status_code == 200
    assert relative_response.content == b"id,value\n1,ok\n"

    prefixed_response = test_client.get(
        "/workspace/download",
        params={"user_id": "alice", "path": "/users/alice/outputs/result.csv"},
    )
    assert prefixed_response.status_code == 200
    assert prefixed_response.content == b"id,value\n1,ok\n"


def test_download_workspace_root_file_resolves_from_workspace_root(client):
    test_client, workspace_root = client
    download_file = workspace_root / "temp" / "Akcay.pdf"
    download_file.parent.mkdir(parents=True, exist_ok=True)
    download_file.write_bytes(b"%PDF-1.4")

    response = test_client.get(
        "/workspace/download/root",
        params={"path": "/temp/Akcay.pdf"},
    )

    assert response.status_code == 200
    assert response.content == b"%PDF-1.4"


def test_download_workspace_root_file_supports_absolute_workspace_path(client):
    test_client, workspace_root = client
    download_file = workspace_root / "outputs" / "result.txt"
    download_file.parent.mkdir(parents=True, exist_ok=True)
    download_file.write_text("ok\n", encoding="utf-8")

    response = test_client.get(
        "/workspace/download/root",
        params={"path": str(download_file.resolve())},
    )

    assert response.status_code == 200
    assert response.content == b"ok\n"


def test_attach_message_files_stores_relative_path_and_validates_user_workspace(client):
    test_client, workspace_root = client
    attach_file = workspace_root / "users" / "alice" / "temp" / "chat_001" / "12_report.csv"
    attach_file.parent.mkdir(parents=True, exist_ok=True)
    attach_file.write_text("a,b\n1,2\n", encoding="utf-8")

    response = test_client.post(
        "/message/attach",
        json={
            "user_id": "alice",
            "thread_id": "chat_001",
            "message_id": 12,
            "attachments": [
                {
                    "path": "/users/alice/temp/chat_001/12_report.csv",
                    "name": "report.csv",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["attachments"] == [
        {
            "file_id": 1,
            "path": "/temp/chat_001/12_report.csv",
            "name": "report.csv",
        }
    ]


def test_attach_message_files_supports_workspace_prefixed_paths(client):
    test_client, workspace_root = client
    attach_file = workspace_root / "users" / "alice" / "temp" / "Akcay.pdf"
    attach_file.parent.mkdir(parents=True, exist_ok=True)
    attach_file.write_bytes(b"%PDF-1.4")

    response = test_client.post(
        "/message/attach",
        json={
            "user_id": "alice",
            "thread_id": "chat_001",
            "message_id": 12,
            "attachments": [
                {
                    "path": "/workspace/temp/Akcay.pdf",
                    "name": "Akcay.pdf",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["attachments"] == [
        {
            "file_id": 1,
            "path": "/temp/Akcay.pdf",
            "name": "Akcay.pdf",
        }
    ]


def test_copy_default_workspace_temp_files_copies_fixed_files_into_user_temp(client):
    test_client, workspace_root = client
    source_files = {
        "Akcay.pdf": b"%PDF-1.4",
        "森林每木调查数据.csv": "col1,col2\n1,2\n".encode("utf-8"),
        "Marxist.docx": b"docx-bytes",
    }

    for filename, content in source_files.items():
        path = workspace_root / "temp" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    response = test_client.post(
        "/workspace/temp/copy-default-files",
        json={"user_id": "alice"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "user_id": "alice",
        "target_dir": "/temp",
        "items": [
            {
                "source_path": "/temp/Akcay.pdf",
                "target_path": "/temp/Akcay.pdf",
                "filename": "Akcay.pdf",
                "status": "copied",
            },
            {
                "source_path": "/temp/森林每木调查数据.csv",
                "target_path": "/temp/森林每木调查数据.csv",
                "filename": "森林每木调查数据.csv",
                "status": "copied",
            },
            {
                "source_path": "/temp/Marxist.docx",
                "target_path": "/temp/Marxist.docx",
                "filename": "Marxist.docx",
                "status": "copied",
            },
        ],
    }

    for filename, content in source_files.items():
        assert (workspace_root / "temp" / filename).read_bytes() == content
        assert (workspace_root / "users" / "alice" / "temp" / filename).read_bytes() == content


def test_rename_workspace_file_and_directory_returns_new_relative_path(client):
    test_client, workspace_root = client
    source = workspace_root / "users" / "alice" / "temp" / "old.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("content", encoding="utf-8")

    response = test_client.post(
        "/workspace/rename",
        json={"user_id": "alice", "path": "/temp/old.txt", "new_name": "new.txt"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "user_id": "alice",
        "source_path": "/temp/old.txt",
        "target_path": "/temp/new.txt",
        "type": "file",
    }
    assert not source.exists()
    assert (source.parent / "new.txt").read_text(encoding="utf-8") == "content"


def test_move_workspace_directory_rejects_existing_target_and_keeps_source(client):
    test_client, workspace_root = client
    user_root = workspace_root / "users" / "alice"
    source = user_root / "temp" / "folder"
    source.mkdir(parents=True, exist_ok=True)
    (source / "item.txt").write_text("content", encoding="utf-8")
    (user_root / "outputs").mkdir(parents=True, exist_ok=True)

    response = test_client.post(
        "/workspace/move",
        json={"user_id": "alice", "path": "/temp/folder", "destination_dir": "/outputs"},
    )

    assert response.status_code == 200
    assert response.json()["target_path"] == "/outputs/folder"
    assert not source.exists()
    assert (user_root / "outputs" / "folder" / "item.txt").read_text(encoding="utf-8") == "content"

    collision = test_client.post(
        "/workspace/move",
        json={"user_id": "alice", "path": "/outputs/folder", "destination_dir": "/temp"},
    )
    assert collision.status_code == 409
