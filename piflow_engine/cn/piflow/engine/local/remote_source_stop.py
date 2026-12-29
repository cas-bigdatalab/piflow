from __future__ import annotations

from typing import Any

from piflow_engine.cn.piflow.engine.local.source_file_stop import SourceFileStop


class RemoteSourceStop(SourceFileStop):
    author_email = ""
    description = (
        "Source stop with a scheduler-visible gRPC target. At runtime it behaves like "
        "a local SourceFileStop after the scheduler chooses the execution node."
    )

    def __init__(self) -> None:
        super().__init__()
        self.node_id = ""
        self.remote_grpc_target = ""

    def set_properties(self, properties: dict[str, Any]) -> None:
        super().set_properties(properties)
        # Legacy metadata, ignored for routing.
        self.node_id = str(properties.get("node_id") or "").strip()
        raw_remote_grpc_target = properties.get("remote_grpc_target", "")
        if not isinstance(raw_remote_grpc_target, str):
            raise TypeError("remote source property 'remote_grpc_target' must be a string")
        self.remote_grpc_target = raw_remote_grpc_target.strip()
        if not self.remote_grpc_target:
            raise ValueError("remote source property 'remote_grpc_target' must not be empty")
