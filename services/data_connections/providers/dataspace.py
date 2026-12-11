from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from requests import exceptions as requests_exceptions

from .dataspace_client import DataspaceClient, DataspaceError
from .dataspace_source import DataspaceSource

from ..contracts import DataSourceProvider, ResourceItem, ResourceListResult, ValidationResult
from ..errors import ProviderConfigurationError, ProviderOperationError


class DataSpaceProvider(DataSourceProvider):
    type_code = "dataspace"
    type_name = "DataSpace"
    category = "file"
    description = "Dataspace 数据空间文件连接"
    capabilities = frozenset(
        {"validate", "list_resources", "read_to_file", "upload_file"}
    )
    source_skill = "dataspace_file_source_stop"

    def config_schema(self) -> list[dict[str, Any]]:
        return [
            {"name": "name", "type": "string", "required": True, "secret": False},
            {"name": "base_url", "type": "string", "required": True, "secret": False},
            {"name": "app_id", "type": "string", "required": True, "secret": False},
            {"name": "auth_code", "type": "password", "required": True, "secret": True},
            {"name": "space_name", "type": "string", "required": True, "secret": False},
            {"name": "ftp_user", "type": "string", "required": True, "secret": False},
            {"name": "ftp_password", "type": "password", "required": True, "secret": True},
            {"name": "logo", "type": "string", "required": False, "secret": False},
        ]

    def list_item(self, source: DataspaceSource) -> dict[str, Any]:
        return {
            "source_id": source.source_id,
            "name": source.name,
            "type": self.type_name,
            "type_code": self.type_code,
            "address": source.base_url,
            "database": source.space_name,
            "logo": source.logo or self.logo,
            "created_at": source.created_at,
            "updated_at": source.updated_at,
            "status": "active",
        }

    def create(self, config: Mapping[str, Any]) -> DataspaceSource:
        from repositories.dataspace_source_repository import insert_dataspace_source
        resolved = self._validate_connection(config)
        record = insert_dataspace_source(**resolved)
        return self._build_source(record)

    def update(self, source_id: str, config: Mapping[str, Any], *, current: Any | None = None) -> DataspaceSource:
        from repositories.dataspace_source_repository import update_dataspace_source as update_source_record
        resolved = self._validate_connection(config)
        record = update_source_record(source_id=self._source_id(source_id), **resolved)
        if not record:
            raise DataspaceError(f"dataspace source not found: {source_id}")
        return self._build_source(record)

    def delete(self, source_id: str) -> None:
        from repositories.dataspace_source_repository import delete_dataspace_source as delete_source_record
        if not delete_source_record(self._source_id(source_id)):
            raise DataspaceError(f"dataspace source not found: {source_id}")

    def get(self, source_id: str) -> DataspaceSource:
        from repositories.dataspace_source_repository import get_dataspace_source_by_id
        record = get_dataspace_source_by_id(self._source_id(source_id))
        if not record:
            raise DataspaceError(f"dataspace source not found: {source_id}")
        return self._build_source(record)

    def list_sources(self) -> list[DataspaceSource]:
        from repositories.dataspace_source_repository import list_dataspace_sources
        return [self._build_source(record) for record in list_dataspace_sources()]

    def normalize_config(self, config: Mapping[str, Any], *, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
        result = dict(config)
        if current:
            for field in ("auth_code", "ftp_password"):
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
            resolved = self._validate_connection(config)
        except ProviderConfigurationError as exc:
            return ValidationResult(
                valid=False,
                type_code=self.type_code,
                source_id=source_id,
                message=str(exc),
            )
        except Exception as exc:
            return ValidationResult(
                valid=False,
                type_code=self.type_code,
                source_id=source_id,
                message=str(exc),
            )

        public_details = {
            key: value
            for key, value in resolved.items()
            if key not in {"auth_code", "ftp_password"}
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
            entries = source.to_client().list_ftp_directory(source.ftp_link, source.ftp_user, source.ftp_password, ftp_subpath=resource)
            result = {"entries": entries, "remotePath": self._join_root_relative(source.root_path, resource)}
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to list Dataspace resources: {exc}",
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
            kind = "directory" if raw_type in {"dir", "directory", "cdir", "pdir"} else "file"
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
            parent=str(result.get("remotePath") or resource),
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
            if not resource.strip():
                raise DataspaceError("relative_path is required")
            target.parent.mkdir(parents=True, exist_ok=True)
            return source.to_client().download_ftp_file(source.ftp_link, source.ftp_user, source.ftp_password, relative_path=resource, local_path=target)
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to read Dataspace resource: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

    def upload_file(
        self,
        config: Mapping[str, Any],
        *,
        local_path: str | Path,
        resource: str,
        source_id: str | None = None,
    ) -> Mapping[str, Any]:
        source_id = self._source_id(source_id)
        try:
            source = self.get(source_id)
            uploaded = source.to_client().upload_ftp_file(source.ftp_link, source.ftp_user, source.ftp_password, space_id=source.space_id, relative_path=resource, local_path=local_path)
            return {"sourceId": source.source_id, "spaceName": source.space_name, "spaceId": source.space_id, "remotePath": self._join_root_relative(source.root_path, resource), "localPath": str(uploaded)}
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to upload Dataspace resource: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

    def upload_directory(
        self,
        config: Mapping[str, Any],
        *,
        remote_relative_path: str,
        local_dir: str | Path,
        source_id: str | None = None,
    ) -> Mapping[str, Any]:
        source_id = self._source_id(source_id)
        source = self.get(source_id)
        if not remote_relative_path.strip():
            raise DataspaceError("remote_relative_path is required")
        try:
            uploaded = source.to_client().upload_ftp_directory(
                source.ftp_link,
                source.ftp_user,
                source.ftp_password,
                space_id=source.space_id,
                local_dir=local_dir,
                remote_subpath=remote_relative_path,
            )
            return {
                "sourceId": source.source_id,
                "spaceName": source.space_name,
                "spaceId": source.space_id,
                "remotePath": self._join_root_relative(source.root_path, remote_relative_path),
                "localDir": str(uploaded),
            }
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to upload Dataspace directory: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

    def check_file(self, source_id: str, *, relative_path: str) -> Mapping[str, Any]:
        source = self.get(self._source_id(source_id))
        normalized = relative_path.strip().strip("/")
        if not normalized:
            raise DataspaceError("relative_path is required")
        parent = str(Path(normalized).parent)
        if parent == ".":
            parent = ""
        filename = Path(normalized).name
        entries = source.to_client().list_ftp_directory(
            source.ftp_link,
            source.ftp_user,
            source.ftp_password,
            ftp_subpath=parent,
        )
        for entry in entries:
            if str(entry.get("name") or "").strip() != filename:
                continue
            if str(entry.get("type") or "").lower() in {"dir", "directory", "cdir", "pdir"}:
                raise DataspaceError(f"dataspace path is a directory: {normalized}")
            return {
                "sourceId": source.source_id,
                "relativePath": normalized,
                "remotePath": self._join_root_relative(source.root_path, normalized),
            }
        raise DataspaceError(f"dataspace file not found: {normalized}")

    @staticmethod
    def _required(config: Mapping[str, Any], field_name: str) -> str:
        value = str(config.get(field_name) or "").strip()
        if not value:
            raise ProviderConfigurationError(f"{field_name} is required")
        return value

    @staticmethod
    def _source_id(source_id: str | None) -> str:
        value = str(source_id or "").strip()
        if not value:
            raise ProviderConfigurationError("source_id is required", type_code="dataspace")
        return value

    def _validate_connection(self, config: Mapping[str, Any]) -> dict[str, Any]:
        base_url = self._required(config, "base_url")
        app_id = self._required(config, "app_id")
        auth_code = self._required(config, "auth_code")
        space_name = self._required(config, "space_name")
        ftp_user = self._required(config, "ftp_user")
        ftp_password = self._required(config, "ftp_password")
        try:
            client = DataspaceClient(base_url=base_url, app_id=app_id, auth_code=auth_code)
            space_id = client.get_space_id_by_name(space_name)
            space_info = client.get_space_info(space_id)
            upload_link = (space_info.get("data") or {}).get("uploadLink") or {}
            ftp_link = str(upload_link.get("ftpLink", "")).strip()
            if not ftp_link:
                raise DataspaceError(f"space info does not contain ftpLink for space_name={space_name}")
            root_path = self._resolve_root_path(ftp_link=ftp_link, space_path=str(upload_link.get("spacePath", "")).strip())
            client.list_ftp_directory(ftp_link, ftp_user, ftp_password, ftp_subpath="")
            data = space_info.get("data") or {}
            return {"name": self._required(config, "name"), "base_url": base_url, "app_id": app_id, "auth_code": auth_code, "space_name": space_name, "space_id": space_id, "ftp_user": ftp_user, "ftp_password": ftp_password, "ftp_link": ftp_link, "webdav_link": str(upload_link.get("webDavLink", "")).strip(), "root_path": root_path, "logo": str(config.get("logo") or "").strip() or str(data.get("spaceLogo") or "")}
        except requests_exceptions.RequestException as exc:
            raise DataspaceError(f"dataspace connection failed: {exc}") from exc

    @staticmethod
    def _build_source(record: Mapping[str, Any]) -> DataspaceSource:
        return DataspaceSource(source_id=str(record["source_id"]), name=str(record.get("name", "") or record["space_name"]), base_url=str(record["base_url"]), app_id=str(record["app_id"]), auth_code=str(record["auth_code"]), space_name=str(record["space_name"]), space_id=str(record["space_id"]), ftp_user=str(record["ftp_user"]), ftp_password=str(record["ftp_password"]), ftp_link=str(record.get("ftp_link", "") or ""), webdav_link=str(record.get("webdav_link", "") or ""), root_path=str(record.get("root_path", "") or ""), logo=str(record.get("logo", "") or ""), created_at=record.get("created_at"), updated_at=record.get("updated_at"))

    @staticmethod
    def _resolve_root_path(*, ftp_link: str, space_path: str) -> str:
        path = urlparse(ftp_link).path.strip()
        if path:
            return path
        normalized = space_path.rstrip("/")
        if normalized:
            return f"/{normalized.rsplit('/', 1)[-1]}"
        raise DataspaceError("unable to resolve dataspace root path from space info")

    @staticmethod
    def _join_root_relative(root_path: str, relative_path: str) -> str:
        if not relative_path.strip() or relative_path.strip() == ".":
            return root_path or "/"
        if relative_path.startswith("/"):
            return relative_path
        return f"{(root_path or '/').rstrip('/')}/{relative_path.lstrip('/')}"
