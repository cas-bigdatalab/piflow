from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .s3_client import S3Client, S3Error
from .s3_source import S3Source

from ..contracts import DataSourceProvider, ResourceItem, ResourceListResult, ValidationResult
from ..errors import ProviderConfigurationError, ProviderOperationError


class S3Provider(DataSourceProvider):
    type_code = "s3"
    type_name = "S3/MinIO"
    category = "file"
    description = "S3 兼容对象存储连接"
    capabilities = frozenset({"validate", "list_resources", "read_to_file"})
    source_skill = "s3_file_source_stop"

    def config_schema(self) -> list[dict[str, Any]]:
        return [
            {"name": "name", "type": "string", "required": True, "secret": False},
            {"name": "endpoint", "type": "string", "required": True, "secret": False},
            {"name": "access_key", "type": "string", "required": True, "secret": True},
            {"name": "secret_key", "type": "password", "required": True, "secret": True},
            {"name": "secure", "type": "boolean", "required": False, "secret": False},
            {"name": "bucket", "type": "string", "required": True, "secret": False},
            {"name": "base_prefix", "type": "string", "required": False, "secret": False},
            {"name": "logo", "type": "string", "required": False, "secret": False},
        ]

    def list_item(self, source: S3Source) -> dict[str, Any]:
        return {
            "source_id": source.source_id,
            "name": source.name,
            "type": self.type_name,
            "type_code": self.type_code,
            "address": source.endpoint,
            "database": source.bucket,
            "logo": source.logo or self.logo,
            "created_at": source.created_at,
            "updated_at": source.updated_at,
            "status": "active",
        }

    def create(self, config: Mapping[str, Any]) -> S3Source:
        from repositories.s3_source_repository import insert_s3_source
        return self._build_source(insert_s3_source(**self._validate_config(config)))

    def update(self, source_id: str, config: Mapping[str, Any], *, current: Any | None = None) -> S3Source:
        from repositories.s3_source_repository import update_s3_source as update_source_record
        values = dict(config)
        if current is not None:
            values["access_key"] = str(values.get("access_key") or getattr(current, "access_key", ""))
            values["secret_key"] = str(values.get("secret_key") or getattr(current, "secret_key", ""))
        record = update_source_record(source_id=self._source_id(source_id), **self._validate_config(values))
        if not record:
            raise S3Error(f"s3 source not found: {source_id}")
        return self._build_source(record)

    def delete(self, source_id: str) -> None:
        from repositories.s3_source_repository import delete_s3_source as delete_source_record
        if not delete_source_record(self._source_id(source_id)):
            raise S3Error(f"s3 source not found: {source_id}")

    def get(self, source_id: str) -> S3Source:
        from repositories.s3_source_repository import get_s3_source_by_id
        record = get_s3_source_by_id(self._source_id(source_id))
        if not record:
            raise S3Error(f"s3 source not found: {source_id}")
        return self._build_source(record)

    def list_sources(self) -> list[S3Source]:
        from repositories.s3_source_repository import list_s3_sources
        return [self._build_source(record) for record in list_s3_sources()]

    def normalize_config(self, config: Mapping[str, Any], *, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
        result = dict(config)
        if current:
            for field in ("access_key", "secret_key"):
                if not str(result.get(field) or ""):
                    result[field] = getattr(current, field, current.get(field, "") if isinstance(current, Mapping) else "")
        return result

    def validate(
        self,
        config: Mapping[str, Any],
        *,
        source_id: str | None = None,
    ) -> ValidationResult:
        try:
            resolved = self._validate_config(config)
        except ProviderConfigurationError as exc:
            return ValidationResult(False, self.type_code, source_id, str(exc))
        except Exception as exc:
            return ValidationResult(False, self.type_code, source_id, str(exc))

        public_details = {
            key: value
            for key, value in resolved.items()
            if key not in {"access_key", "secret_key"}
        }
        return ValidationResult(
            valid=True,
            type_code=self.type_code,
            source_id=source_id,
            details=public_details,
        )

    def list_resources(
        self,
        config: Mapping[str, Any],
        *,
        resource: str = "",
        keyword: str = "",
        source_id: str | None = None,
    ) -> ResourceListResult:
        source_id = self._source_id(source_id)
        try:
            source = self.get(source_id)
            normalized = self._normalize_optional_relative_path(resource)
            objects = source.to_client().list_objects(source.bucket, prefix=self._build_list_prefix(source.base_prefix, normalized), recursive=False)
            result = {"entries": self._collect_directory_entries(objects=objects, base_prefix=source.base_prefix, current_relative=normalized), "path": normalized}
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to list S3 resources: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

        items = []
        for entry in result.get("entries") or []:
            if not isinstance(entry, Mapping):
                continue
            name = str(entry.get("name") or "").strip()
            path = str(entry.get("path") or name).strip().strip("/")
            if keyword and keyword.lower() not in name.lower():
                continue
            if not path:
                continue
            raw_type = str(entry.get("type") or "").lower()
            kind = "directory" if raw_type in {"dir", "directory"} else "file"
            items.append(
                ResourceItem(
                    name=name or path.rsplit("/", 1)[-1],
                    resource=path,
                    kind=kind,
                    metadata=dict(entry),
                )
            )
        return ResourceListResult(
            type_code=self.type_code,
            source_id=source_id,
            items=tuple(items),
            parent=str(result.get("path") or resource),
        )

    def read_to_file(
        self,
        config: Mapping[str, Any],
        *,
        resource: str,
        target_path: str | Path,
        source_id: str | None = None,
    ) -> Path:
        source_id = self._source_id(source_id)
        target = Path(target_path).expanduser().resolve()
        try:
            source = self.get(source_id)
            relative = self._normalize_required_relative_path(resource)
            target.parent.mkdir(parents=True, exist_ok=True)
            key = self._join_object_key(source.base_prefix, relative)
            source.to_client().stat_object(source.bucket, key)
            source.to_client().download_object(source.bucket, key, target)
            return target
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to read S3 resource: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

    @staticmethod
    def _required(config: Mapping[str, Any], field_name: str) -> str:
        normalized = str(config.get(field_name) or "").strip()
        if not normalized:
            raise ProviderConfigurationError(f"{field_name} is required")
        return normalized

    @staticmethod
    def _source_id(source_id: str | None) -> str:
        normalized = str(source_id or "").strip()
        if not normalized:
            raise ProviderConfigurationError("source_id is required", type_code="s3")
        return normalized

    def _validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        name = self._required(config, "name")
        endpoint = self._normalize_endpoint(config.get("endpoint"))
        access_key = self._required(config, "access_key")
        secret_key = self._required(config, "secret_key")
        bucket = self._normalize_bucket_name(config.get("bucket"))
        base_prefix = self._normalize_base_prefix(config.get("base_prefix"))
        secure = bool(config.get("secure", False))
        S3Client(endpoint=endpoint, access_key=access_key, secret_key=secret_key, secure=secure).validate_connection(bucket, prefix=f"{base_prefix}/" if base_prefix else "")
        return {"name": name, "endpoint": endpoint, "access_key": access_key, "secret_key": secret_key, "secure": secure, "bucket": bucket, "base_prefix": base_prefix, "logo": str(config.get("logo") or "").strip()}

    @staticmethod
    def _build_source(record: Mapping[str, Any]) -> S3Source:
        return S3Source(source_id=str(record["source_id"]), name=str(record.get("name", "") or ""), endpoint=str(record["endpoint"]), access_key=str(record["access_key"]), secret_key=str(record["secret_key"]), secure=bool(record.get("secure", False)), bucket=str(record["bucket"]), base_prefix=S3Provider._normalize_base_prefix(record.get("base_prefix", "")), logo=str(record.get("logo", "") or ""), created_at=record.get("created_at"), updated_at=record.get("updated_at"))

    @staticmethod
    def _normalize_endpoint(endpoint: Any) -> str:
        value = S3Provider._required_value(endpoint, "endpoint").removeprefix("http://").removeprefix("https://").rstrip("/")
        if not value:
            raise ValueError("endpoint is required")
        return value

    @staticmethod
    def _normalize_bucket_name(bucket: Any) -> str:
        value = S3Provider._required_value(bucket, "bucket")
        if "/" in value:
            raise ValueError("bucket is invalid")
        return value

    @staticmethod
    def _required_value(value: Any, field_name: str) -> str:
        value = str(value or "").strip()
        if not value:
            raise ValueError(f"{field_name} is required")
        return value

    @staticmethod
    def _normalize_base_prefix(value: Any) -> str:
        raw = str(value or "").strip().strip("/")
        if not raw:
            return ""
        parts = Path(raw).parts
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError("base_prefix is invalid")
        return "/".join(parts)

    @classmethod
    def _normalize_optional_relative_path(cls, value: Any) -> str:
        raw = str(value or "").strip().strip("/")
        if not raw:
            return ""
        parts = Path(raw).parts
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError("relative_path is invalid")
        return "/".join(parts)

    @classmethod
    def _normalize_required_relative_path(cls, value: Any) -> str:
        result = cls._normalize_optional_relative_path(value)
        if not result:
            raise ValueError("relative_path is required")
        return result

    @classmethod
    def _join_object_key(cls, base_prefix: str, relative_path: str) -> str:
        prefix = cls._normalize_base_prefix(base_prefix)
        return f"{prefix}/{relative_path}" if prefix else relative_path

    @classmethod
    def _build_list_prefix(cls, base_prefix: str, relative_path: str) -> str:
        key = cls._join_object_key(base_prefix, relative_path) if relative_path else cls._normalize_base_prefix(base_prefix)
        return f"{key}/" if key else ""

    @classmethod
    def _collect_directory_entries(cls, *, objects: Any, base_prefix: str, current_relative: str) -> list[dict[str, Any]]:
        prefix = cls._normalize_base_prefix(base_prefix)
        items = []
        for entry in objects:
            name = str(getattr(entry, "object_name", "") or "").strip("/")
            if prefix and name.startswith(prefix + "/"):
                name = name[len(prefix) + 1:]
            if current_relative and name.startswith(current_relative + "/"):
                name = name[len(current_relative) + 1:]
            if not name or "/" in name:
                continue
            is_dir = bool(getattr(entry, "is_dir", False))
            items.append({"name": name, "path": f"{current_relative}/{name}".strip("/"), "type": "directory" if is_dir else "file", "size": None if is_dir else getattr(entry, "size", None)})
        return sorted(items, key=lambda item: (item["type"] != "directory", item["name"]))
