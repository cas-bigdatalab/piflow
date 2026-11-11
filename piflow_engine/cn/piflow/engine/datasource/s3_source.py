from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from piflow_engine.cn.piflow.engine.datasource.s3_client import S3Client


@dataclass(frozen=True)
class S3Source:
    """A registered S3-compatible source bound to one bucket and prefix."""

    source_id: str
    name: str
    endpoint: str
    access_key: str
    secret_key: str
    secure: bool
    bucket: str
    base_prefix: str
    logo: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def to_client(self) -> S3Client:
        return S3Client(
            endpoint=self.endpoint,
            access_key=self.access_key,
            secret_key=self.secret_key,
            secure=self.secure,
        )
