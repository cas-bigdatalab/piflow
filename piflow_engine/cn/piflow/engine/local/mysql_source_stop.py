from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from piflow_engine.cn.piflow.core.artifact import FileArtifact
from piflow_engine.cn.piflow.core.runtime_context import JobContext, ProcessContext
from piflow_engine.cn.piflow.core.stop import ConfigurableStop
from piflow_engine.cn.piflow.core.stream import DEFAULT_PORT, JobInputStream, JobOutputStream
from piflow_engine.cn.piflow.engine.local.constants import RUNNER_CONTEXT_WORKSPACE_ROOT
from piflow_engine.cn.piflow.runtime.logging.path_utils import safe_name
from services.data_connections import default_registry


def export_mysql_source_table(
    source_id: str,
    *,
    table_name: str,
    target_path: str | Path,
) -> dict[str, str]:
    exported = default_registry.get("mysql").read_to_file(
        {},
        source_id=source_id,
        resource=table_name,
        target_path=target_path,
    )
    return {"local_path": str(exported), "source_id": source_id, "table_name": table_name}


class DataMysqlSourceStop(ConfigurableStop):
    author_email = ""
    description = "Export a table from a registered MySQL source as a local CSV file."
    inport_list: list[str] = []
    outport_list = [DEFAULT_PORT]
    is_data_source = True

    def __init__(self) -> None:
        super().__init__()
        self.source_id = ""
        self.table_name = ""
        self._workspace_root: Path | None = None

    def set_properties(self, properties: dict[str, Any]) -> None:
        raw_source_id = properties.get("source_id", "")
        if not isinstance(raw_source_id, str):
            raise TypeError("mysql source property 'source_id' must be a string")
        self.source_id = raw_source_id.strip()
        if not self.source_id:
            raise ValueError("mysql source property 'source_id' must not be empty")

        raw_table_name = properties.get("table_name", "")
        if not isinstance(raw_table_name, str):
            raise TypeError("mysql source property 'table_name' must be a string")
        self.table_name = raw_table_name.strip()
        if not self.table_name:
            raise ValueError("mysql source property 'table_name' must not be empty")

    def initialize(self, ctx: ProcessContext) -> None:
        workspace_root = ctx.get(RUNNER_CONTEXT_WORKSPACE_ROOT, ".piflow/workspace")
        self._workspace_root = Path(str(workspace_root)).expanduser().resolve()
        self._workspace_root.mkdir(parents=True, exist_ok=True)

    def perform(
        self,
        inputs: JobInputStream,
        outputs: JobOutputStream,
        ctx: JobContext,
    ) -> None:
        if self._workspace_root is None:
            raise RuntimeError("workspace root is not initialized")

        target_path = self._prepare_output_path(ctx)
        result = export_mysql_source_table(
            self.source_id,
            table_name=self.table_name,
            target_path=target_path,
        )
        artifact = FileArtifact(path=str(Path(result["local_path"]).resolve())).with_metadata(
            sourceId=result["source_id"],
            databaseName=result["database_name"],
            tableName=result["table_name"],
        )
        outputs.write(artifact, DEFAULT_PORT)

    def _prepare_output_path(self, ctx: JobContext) -> Path:
        if self._workspace_root is None:
            raise RuntimeError("workspace root is not initialized")

        process_id = ctx.get_process_context().get_process().pid()
        stop_name = safe_name(ctx.get_stop_job().get_stop_name())
        job_id = ctx.get_stop_job().jid
        output_dir = (
            self._workspace_root
            / process_id
            / f"{stop_name}_{job_id}_{uuid.uuid4().hex[:8]}"
            / "output"
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir / "data.csv"
