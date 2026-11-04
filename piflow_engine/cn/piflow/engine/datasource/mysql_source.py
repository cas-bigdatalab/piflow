from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from piflow_engine.cn.piflow.engine.datasource.mysql_client import MysqlClient


@dataclass(frozen=True)
class MysqlSource:
    """A registered MySQL connection bound to one database."""

    source_id: str
    name: str
    host: str
    port: int
    username: str
    password: str
    database_name: str
    address: str = ""
    charset: str = "utf8mb4"
    ssl_enabled: bool = False
    logo: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def to_client(self) -> MysqlClient:
        return MysqlClient(
            host=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            database_name=self.database_name,
            charset=self.charset,
            ssl_enabled=self.ssl_enabled,
        )
