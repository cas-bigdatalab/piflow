import logging

from fastapi import HTTPException, APIRouter
from pathlib import Path

from pydantic import BaseModel

from piflow_engine.cn.piflow.engine.datasource import (
    DataspaceError,
    DataspaceSource,
    S3Error,
    S3Source,
)
from piflow_engine.cn.piflow.engine.datasource.mysql_client import MysqlError
from piflow_engine.cn.piflow.engine.datasource.mysql_source import MysqlSource
from routers.workspace_router import resolve_user_workspace_path
from runtime.workspace_manager import WorkspaceManager
from services.datasource_catalog_service import list_datasource_catalog, get_datasource_catalog_detail
from services.dataspace_source_service import create_dataspace_source, update_dataspace_source, delete_dataspace_source, \
    list_registered_dataspace_sources, get_dataspace_source, list_dataspace_source_directory, \
    validate_dataspace_source_connection, validate_registered_dataspace_source, upload_dataspace_source_file
from services.mysql_source_service import (
    create_mysql_source,
    delete_mysql_source,
    get_mysql_source,
    list_mysql_source_columns,
    list_mysql_source_tables,
    list_registered_mysql_sources,
    update_mysql_source,
    validate_mysql_source_connection,
    validate_registered_mysql_source,
)
from services.s3_source_service import (
    create_s3_source,
    delete_s3_source,
    get_s3_source,
    list_registered_s3_sources,
    list_s3_source_directory,
    update_s3_source,
    validate_s3_source_connection,
    validate_registered_s3_source,
)

log = logging.getLogger("flow.api")
router = APIRouter(tags=["Dataspaces & Data Sources"])

class CreateDataspaceSourceRequest(BaseModel):
    name: str
    base_url: str
    app_id: str
    auth_code: str
    space_name: str
    ftp_user: str
    ftp_password: str
    logo: str = ""


class UpdateDataspaceSourceRequest(CreateDataspaceSourceRequest):
    source_id: str


class DataspaceSourceDetailRequest(BaseModel):
    source_id: str


class DataspaceSourceDirectoryListRequest(BaseModel):
    source_id: str
    path: str = ""


class ValidateDataspaceSourceRequest(BaseModel):
    base_url: str
    app_id: str
    auth_code: str
    space_name: str
    ftp_user: str
    ftp_password: str


class ValidateRegisteredDataspaceSourceRequest(BaseModel):
    source_id: str


class DatasourceCatalogDetailRequest(BaseModel):
    type_code: str


class UploadWorkspaceFileToDataspaceRequest(BaseModel):
    user_id: str
    source_id: str
    workspace_path: str
    target_dir: str = ""


class BatchUploadWorkspacePathsToDataspaceRequest(BaseModel):
    user_id: str
    source_id: str
    workspace_paths: list[str]
    target_dir: str = ""


class CreateMysqlSourceRequest(BaseModel):
    name: str
    host: str
    port: int = 3306
    username: str
    password: str
    database_name: str
    charset: str = "utf8mb4"
    ssl_enabled: bool = False
    logo: str = ""


class UpdateMysqlSourceRequest(CreateMysqlSourceRequest):
    source_id: str
    password: str = ""


class MysqlSourceDetailRequest(BaseModel):
    source_id: str


class ValidateMysqlSourceRequest(BaseModel):
    host: str
    port: int = 3306
    username: str
    password: str
    database_name: str
    charset: str = "utf8mb4"
    ssl_enabled: bool = False


class MysqlSourceTableListRequest(BaseModel):
    source_id: str
    keyword: str = ""


class MysqlSourceTableColumnsRequest(BaseModel):
    source_id: str
    table_name: str


class CreateS3SourceRequest(BaseModel):
    name: str
    endpoint: str
    access_key: str
    secret_key: str
    secure: bool = False
    bucket: str
    base_prefix: str = ""
    logo: str = ""


class ValidateS3SourceRequest(BaseModel):
    endpoint: str
    access_key: str
    secret_key: str
    secure: bool = False
    bucket: str
    base_prefix: str = ""


class UpdateS3SourceRequest(CreateS3SourceRequest):
    source_id: str
    access_key: str = ""
    secret_key: str = ""


class S3SourceDetailRequest(BaseModel):
    source_id: str


class S3SourceDirectoryListRequest(BaseModel):
    source_id: str
    path: str = ""


def _serialize_dataspace_source(source: DataspaceSource) -> dict[str, object]:
    return {
        "source_id": source.source_id,
        "name": source.name,
        "base_url": source.base_url,
        "app_id": source.app_id,
        "auth_code": _mask_secret(source.auth_code),
        "space_name": source.space_name,
        "space_id": source.space_id,
        "ftp_user": source.ftp_user,
        "ftp_password": _mask_secret(source.ftp_password),
        "ftp_link": source.ftp_link,
        "webdav_link": source.webdav_link,
        "root_path": source.root_path,
        "logo": source.logo,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
    }

def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "*" * len(value)
    return f"{value[:3]}***{value[-2:]}"

def _serialize_dataspace_source_list_item(source: DataspaceSource) -> dict[str, object]:
    return {
        "source_id": source.source_id,
        "name": source.name,
        "base_url": source.base_url,
        "address": source.base_url,
        "database_name": source.space_name,
        "logo": source.logo,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
        "type_code": "dataspace",
        "type": "dataspace",
    }


def _serialize_mysql_source(source: MysqlSource) -> dict[str, object]:
    return {
        "source_id": source.source_id,
        "name": source.name,
        "host": source.host,
        "port": source.port,
        "username": source.username,
        "password": _mask_secret(source.password),
        "database_name": source.database_name,
        "address": source.address,
        "charset": source.charset,
        "ssl_enabled": source.ssl_enabled,
        "logo": source.logo,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
        "type_code": "mysql",
        "type": "mysql",
    }


def _serialize_mysql_source_list_item(source: MysqlSource) -> dict[str, object]:
    return {
        "source_id": source.source_id,
        "name": source.name,
        "host": source.host,
        "port": source.port,
        "database_name": source.database_name,
        "address": source.address,
        "charset": source.charset,
        "ssl_enabled": source.ssl_enabled,
        "logo": source.logo,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
        "type_code": "mysql",
        "type": "mysql",
    }


def _serialize_s3_source(source: S3Source) -> dict[str, object]:
    return {
        "source_id": source.source_id,
        "name": source.name,
        "endpoint": source.endpoint,
        "access_key": _mask_secret(source.access_key),
        "secret_key": _mask_secret(source.secret_key),
        "secure": source.secure,
        "bucket": source.bucket,
        "base_prefix": source.base_prefix,
        "logo": source.logo,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
        "type_code": "s3",
        "type": "s3",
    }


def _serialize_s3_source_list_item(source: S3Source) -> dict[str, object]:
    return {
        "source_id": source.source_id,
        "name": source.name,
        "endpoint": source.endpoint,
        "secure": source.secure,
        "bucket": source.bucket,
        "base_prefix": source.base_prefix,
        "logo": source.logo,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
        "type_code": "s3",
        "type": "s3",
    }


def _iter_user_workspace_upload_files(
    workspace: WorkspaceManager,
    user_id: str,
    paths: list[str],
) -> list[tuple[Path, str]]:
    if not user_id.strip():
        raise HTTPException(status_code=400, detail="user_id is required")
    if not paths:
        raise HTTPException(status_code=400, detail="workspace_paths is required")

    user_root = workspace.get_user_root(user_id).resolve()
    files: list[tuple[Path, str]] = []
    seen: set[Path] = set()

    for raw_path in paths:
        target = resolve_user_workspace_path(workspace, user_id, raw_path)
        if not target.exists():
            raise HTTPException(status_code=404, detail=f"path not found: {raw_path}")
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            candidates = sorted(
                (item for item in target.rglob("*") if item.is_file()),
                key=lambda item: str(item).lower(),
            )
        else:
            raise HTTPException(status_code=400, detail=f"path is not a file or directory: {raw_path}")

        for file_path in candidates:
            if file_path in seen:
                continue
            seen.add(file_path)
            relative_path = file_path.relative_to(user_root).as_posix()
            files.append((file_path, relative_path))

    return files


@router.post("/dataspace/source/create")
async def create_dataspace_source_api(req: CreateDataspaceSourceRequest):
    try:
        source = create_dataspace_source(
            name=req.name.strip(),
            base_url=req.base_url.strip(),
            app_id=req.app_id.strip(),
            auth_code=req.auth_code.strip(),
            space_name=req.space_name.strip(),
            ftp_user=req.ftp_user.strip(),
            ftp_password=req.ftp_password,
            logo=req.logo.strip(),
        )
    except (ValueError, DataspaceError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to create dataspace source base_url=%s app_id=%s space_name=%s",
            req.base_url,
            req.app_id,
            req.space_name,
        )
        raise HTTPException(status_code=500, detail="failed to create dataspace source")

    return {
        "code": 200,
        "result": {
            "source": _serialize_dataspace_source(source),
        },
    }


@router.post("/dataspace/source/update")
async def update_dataspace_source_api(req: UpdateDataspaceSourceRequest):
    try:
        source = update_dataspace_source(
            source_id=req.source_id.strip(),
            name=req.name.strip(),
            base_url=req.base_url.strip(),
            app_id=req.app_id.strip(),
            auth_code=req.auth_code.strip(),
            space_name=req.space_name.strip(),
            ftp_user=req.ftp_user.strip(),
            ftp_password=req.ftp_password,
            logo=req.logo.strip(),
        )
    except (ValueError, DataspaceError) as exc:
        status_code = 404 if "dataspace source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to update dataspace source source_id=%s base_url=%s app_id=%s space_name=%s",
            req.source_id,
            req.base_url,
            req.app_id,
            req.space_name,
        )
        raise HTTPException(status_code=500, detail="failed to update dataspace source")

    return {
        "code": 200,
        "result": {
            "source": _serialize_dataspace_source(source),
        },
    }


@router.post("/dataspace/source/delete")
async def delete_dataspace_source_api(req: DataspaceSourceDetailRequest):
    try:
        delete_dataspace_source(req.source_id.strip())
    except DataspaceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to delete dataspace source source_id=%s", req.source_id)
        raise HTTPException(status_code=500, detail="failed to delete dataspace source")

    return {
        "code": 200,
        "result": {
            "source_id": req.source_id.strip(),
        },
    }


@router.post("/dataspace/source/list")
async def list_dataspace_sources_api():
    try:
        dataspace_items = list_registered_dataspace_sources()
        mysql_items = list_registered_mysql_sources()
        s3_items = list_registered_s3_sources()
    except Exception:
        log.exception("failed to list data source instances")
        raise HTTPException(status_code=500, detail="failed to list data source instances")

    items = [
        _serialize_dataspace_source_list_item(item)
        for item in dataspace_items
    ] + [
        _serialize_mysql_source_list_item(item)
        for item in mysql_items
    ] + [
        _serialize_s3_source_list_item(item)
        for item in s3_items
    ]

    return {
        "code": 200,
        "result": {
            "items": items,
        },
    }


@router.post("/dataspace/source/detail")
async def get_dataspace_source_detail_api(req: DataspaceSourceDetailRequest):
    try:
        source = get_dataspace_source(req.source_id.strip())
    except DataspaceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to get dataspace source detail source_id=%s", req.source_id)
        raise HTTPException(status_code=500, detail="failed to get dataspace source detail")

    return {
        "code": 200,
        "result": {
            "source": _serialize_dataspace_source(source),
        },
    }


@router.post("/dataspace/source/directory/list")
async def list_dataspace_source_directory_api(req: DataspaceSourceDirectoryListRequest):
    try:
        result = list_dataspace_source_directory(
            req.source_id.strip(),
            relative_path=req.path.strip(),
        )
    except DataspaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to list dataspace source directory source_id=%s path=%s",
            req.source_id,
            req.path,
        )
        raise HTTPException(status_code=500, detail="failed to list dataspace source directory")

    return {
        "code": 200,
        "result": result,
    }


@router.post("/dataspace/source/validate")
async def validate_dataspace_source_api(req: ValidateDataspaceSourceRequest):
    try:
        result = validate_dataspace_source_connection(
            base_url=req.base_url.strip(),
            app_id=req.app_id.strip(),
            auth_code=req.auth_code.strip(),
            space_name=req.space_name.strip(),
            ftp_user=req.ftp_user.strip(),
            ftp_password=req.ftp_password,
            logo="",
        )
    except (ValueError, DataspaceError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to validate dataspace source base_url=%s app_id=%s space_name=%s",
            req.base_url,
            req.app_id,
            req.space_name,
        )
        raise HTTPException(status_code=500, detail="failed to validate dataspace source")

    return {
        "code": 200,
        "result": {
            "valid": True,
            "space_name": result["space_name"],
            "space_id": result["space_id"],
            "ftp_link": result["ftp_link"],
            "webdav_link": result["webdav_link"],
            "root_path": result["root_path"],
            "logo": result["logo"],
        },
    }


@router.post("/dataspace/source/validate/by-id")
async def validate_registered_dataspace_source_api(req: ValidateRegisteredDataspaceSourceRequest):
    try:
        result = validate_registered_dataspace_source(req.source_id.strip())
    except (ValueError, DataspaceError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to validate registered dataspace source source_id=%s",
            req.source_id,
        )
        raise HTTPException(status_code=500, detail="failed to validate registered dataspace source")

    return {
        "code": 200,
        "result": {
            "valid": True,
            "source_id": result["source_id"],
            "space_name": result["space_name"],
            "space_id": result["space_id"],
            "ftp_link": result["ftp_link"],
            "webdav_link": result["webdav_link"],
            "root_path": result["root_path"],
            "logo": result["logo"],
        },
    }


@router.post("/dataspace/mysql/source/create")
async def create_mysql_source_api(req: CreateMysqlSourceRequest):
    try:
        source = create_mysql_source(
            name=req.name.strip(),
            host=req.host.strip(),
            port=req.port,
            username=req.username.strip(),
            password=req.password,
            database_name=req.database_name.strip(),
            charset=req.charset.strip() or "utf8mb4",
            ssl_enabled=req.ssl_enabled,
            logo=req.logo.strip(),
        )
    except (ValueError, MysqlError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to create mysql source host=%s port=%s database_name=%s",
            req.host,
            req.port,
            req.database_name,
        )
        raise HTTPException(status_code=500, detail="failed to create mysql source")

    return {
        "code": 200,
        "result": {
            "source": _serialize_mysql_source(source),
        },
    }


@router.post("/dataspace/mysql/source/update")
async def update_mysql_source_api(req: UpdateMysqlSourceRequest):
    try:
        source = update_mysql_source(
            source_id=req.source_id.strip(),
            name=req.name.strip(),
            host=req.host.strip(),
            port=req.port,
            username=req.username.strip(),
            password=req.password,
            database_name=req.database_name.strip(),
            charset=req.charset.strip() or "utf8mb4",
            ssl_enabled=req.ssl_enabled,
            logo=req.logo.strip(),
        )
    except (ValueError, MysqlError) as exc:
        status_code = 404 if "mysql source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to update mysql source source_id=%s host=%s port=%s database_name=%s",
            req.source_id,
            req.host,
            req.port,
            req.database_name,
        )
        raise HTTPException(status_code=500, detail="failed to update mysql source")

    return {
        "code": 200,
        "result": {
            "source": _serialize_mysql_source(source),
        },
    }


@router.post("/dataspace/mysql/source/delete")
async def delete_mysql_source_api(req: MysqlSourceDetailRequest):
    try:
        delete_mysql_source(req.source_id.strip())
    except MysqlError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to delete mysql source source_id=%s", req.source_id)
        raise HTTPException(status_code=500, detail="failed to delete mysql source")

    return {
        "code": 200,
        "result": {
            "source_id": req.source_id.strip(),
        },
    }


@router.post("/dataspace/mysql/source/list")
async def list_mysql_sources_api():
    try:
        items = list_registered_mysql_sources()
    except Exception:
        log.exception("failed to list mysql sources")
        raise HTTPException(status_code=500, detail="failed to list mysql sources")

    return {
        "code": 200,
        "result": {
            "items": [_serialize_mysql_source_list_item(item) for item in items],
        },
    }


@router.post("/dataspace/mysql/source/detail")
async def get_mysql_source_detail_api(req: MysqlSourceDetailRequest):
    try:
        source = get_mysql_source(req.source_id.strip())
    except (ValueError, MysqlError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to get mysql source detail source_id=%s", req.source_id)
        raise HTTPException(status_code=500, detail="failed to get mysql source detail")

    return {
        "code": 200,
        "result": {
            "source": _serialize_mysql_source(source),
        },
    }


@router.post("/dataspace/mysql/source/validate")
async def validate_mysql_source_api(req: ValidateMysqlSourceRequest):
    try:
        result = validate_mysql_source_connection(
            name="mysql validation",
            host=req.host.strip(),
            port=req.port,
            username=req.username.strip(),
            password=req.password,
            database_name=req.database_name.strip(),
            charset=req.charset.strip() or "utf8mb4",
            ssl_enabled=req.ssl_enabled,
            logo="",
        )
    except (ValueError, MysqlError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to validate mysql source host=%s port=%s database_name=%s",
            req.host,
            req.port,
            req.database_name,
        )
        raise HTTPException(status_code=500, detail="failed to validate mysql source")

    return {
        "code": 200,
        "result": {
            "valid": True,
            "host": result["host"],
            "port": result["port"],
            "database_name": result["database_name"],
            "address": result["address"],
            "charset": result["charset"],
            "ssl_enabled": result["ssl_enabled"],
        },
    }


@router.post("/dataspace/mysql/source/validate/by-id")
async def validate_registered_mysql_source_api(req: MysqlSourceDetailRequest):
    try:
        result = validate_registered_mysql_source(req.source_id.strip())
    except (ValueError, MysqlError) as exc:
        status_code = 404 if "mysql source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to validate registered mysql source source_id=%s",
            req.source_id,
        )
        raise HTTPException(
            status_code=500,
            detail="failed to validate registered mysql source",
        )

    return {
        "code": 200,
        "result": {
            "valid": True,
            "source_id": result["source_id"],
            "host": result["host"],
            "port": result["port"],
            "database_name": result["database_name"],
            "address": result["address"],
            "charset": result["charset"],
            "ssl_enabled": result["ssl_enabled"],
        },
    }


@router.post("/dataspace/mysql/source/table/list")
async def list_mysql_source_tables_api(req: MysqlSourceTableListRequest):
    try:
        source = get_mysql_source(req.source_id.strip())
        tables = list_mysql_source_tables(
            req.source_id.strip(),
            keyword=req.keyword.strip(),
        )
    except (ValueError, MysqlError) as exc:
        status_code = 404 if "mysql source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to list mysql source tables source_id=%s keyword=%s",
            req.source_id,
            req.keyword,
        )
        raise HTTPException(status_code=500, detail="failed to list mysql source tables")

    return {
        "code": 200,
        "result": {
            "source_id": source.source_id,
            "database_name": source.database_name,
            "tables": tables,
        },
    }


@router.post("/dataspace/mysql/source/table/columns")
async def list_mysql_source_columns_api(req: MysqlSourceTableColumnsRequest):
    try:
        source = get_mysql_source(req.source_id.strip())
        columns = list_mysql_source_columns(
            req.source_id.strip(),
            table_name=req.table_name.strip(),
        )
    except (ValueError, MysqlError) as exc:
        status_code = 404 if "mysql source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to list mysql source columns source_id=%s table_name=%s",
            req.source_id,
            req.table_name,
        )
        raise HTTPException(status_code=500, detail="failed to list mysql source columns")

    return {
        "code": 200,
        "result": {
            "source_id": source.source_id,
            "database_name": source.database_name,
            "table_name": req.table_name.strip(),
            "columns": columns,
        },
    }


@router.post("/s3/source/create")
async def create_s3_source_api(req: CreateS3SourceRequest):
    try:
        source = create_s3_source(
            name=req.name.strip(),
            endpoint=req.endpoint.strip(),
            access_key=req.access_key.strip(),
            secret_key=req.secret_key,
            secure=req.secure,
            bucket=req.bucket.strip(),
            base_prefix=req.base_prefix.strip(),
            logo=req.logo.strip(),
        )
    except (ValueError, S3Error) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to create s3 source endpoint=%s bucket=%s",
            req.endpoint,
            req.bucket,
        )
        raise HTTPException(status_code=500, detail="failed to create s3 source")

    return {
        "code": 200,
        "result": {
            "source": _serialize_s3_source(source),
        },
    }


@router.post("/s3/source/validate")
async def validate_s3_source_api(req: ValidateS3SourceRequest):
    try:
        result = validate_s3_source_connection(
            name="s3 validation",
            endpoint=req.endpoint.strip(),
            access_key=req.access_key.strip(),
            secret_key=req.secret_key,
            secure=req.secure,
            bucket=req.bucket.strip(),
            base_prefix=req.base_prefix.strip(),
            logo="",
        )
    except (ValueError, S3Error) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to validate s3 source endpoint=%s bucket=%s",
            req.endpoint,
            req.bucket,
        )
        raise HTTPException(status_code=500, detail="failed to validate s3 source")

    return {
        "code": 200,
        "result": {
            "valid": True,
            "endpoint": result["endpoint"],
            "secure": result["secure"],
            "bucket": result["bucket"],
            "base_prefix": result["base_prefix"],
        },
    }


@router.post("/s3/source/validate/by-id")
async def validate_registered_s3_source_api(req: S3SourceDetailRequest):
    try:
        result = validate_registered_s3_source(req.source_id.strip())
    except (ValueError, S3Error) as exc:
        status_code = 404 if "s3 source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to validate registered s3 source source_id=%s",
            req.source_id,
        )
        raise HTTPException(
            status_code=500,
            detail="failed to validate registered s3 source",
        )

    return {
        "code": 200,
        "result": {
            "valid": True,
            "source_id": result["source_id"],
            "endpoint": result["endpoint"],
            "secure": result["secure"],
            "bucket": result["bucket"],
            "base_prefix": result["base_prefix"],
        },
    }


@router.post("/s3/source/update")
async def update_s3_source_api(req: UpdateS3SourceRequest):
    try:
        source = update_s3_source(
            source_id=req.source_id.strip(),
            name=req.name.strip(),
            endpoint=req.endpoint.strip(),
            access_key=req.access_key.strip(),
            secret_key=req.secret_key,
            secure=req.secure,
            bucket=req.bucket.strip(),
            base_prefix=req.base_prefix.strip(),
            logo=req.logo.strip(),
        )
    except (ValueError, S3Error) as exc:
        status_code = 404 if "s3 source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to update s3 source source_id=%s endpoint=%s bucket=%s",
            req.source_id,
            req.endpoint,
            req.bucket,
        )
        raise HTTPException(status_code=500, detail="failed to update s3 source")

    return {
        "code": 200,
        "result": {
            "source": _serialize_s3_source(source),
        },
    }


@router.post("/s3/source/delete")
async def delete_s3_source_api(req: S3SourceDetailRequest):
    try:
        delete_s3_source(req.source_id.strip())
    except S3Error as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to delete s3 source source_id=%s", req.source_id)
        raise HTTPException(status_code=500, detail="failed to delete s3 source")

    return {
        "code": 200,
        "result": {
            "source_id": req.source_id.strip(),
        },
    }


@router.post("/s3/source/list")
async def list_s3_sources_api():
    try:
        items = list_registered_s3_sources()
    except Exception:
        log.exception("failed to list s3 sources")
        raise HTTPException(status_code=500, detail="failed to list s3 sources")

    return {
        "code": 200,
        "result": {
            "items": [_serialize_s3_source_list_item(item) for item in items],
        },
    }


@router.post("/s3/source/detail")
async def get_s3_source_detail_api(req: S3SourceDetailRequest):
    try:
        source = get_s3_source(req.source_id.strip())
    except (ValueError, S3Error) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to get s3 source detail source_id=%s",
            req.source_id,
        )
        raise HTTPException(status_code=500, detail="failed to get s3 source detail")

    return {
        "code": 200,
        "result": {
            "source": _serialize_s3_source(source),
        },
    }


@router.post("/s3/source/directory/list")
async def list_s3_source_directory_api(req: S3SourceDirectoryListRequest):
    try:
        result = list_s3_source_directory(
            req.source_id.strip(),
            relative_path=req.path.strip(),
        )
    except (ValueError, S3Error) as exc:
        status_code = 404 if "s3 source not found" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to list s3 source directory source_id=%s path=%s",
            req.source_id,
            req.path,
        )
        raise HTTPException(status_code=500, detail="failed to list s3 source directory")

    return {
        "code": 200,
        "result": result,
    }


@router.post("/dataspace/source/workspace/file/upload")
async def upload_workspace_file_to_dataspace_api(req: UploadWorkspaceFileToDataspaceRequest):
    workspace = WorkspaceManager()
    user_id = req.user_id.strip()
    source_id = req.source_id.strip()
    workspace_path = req.workspace_path.strip()
    target_dir = req.target_dir.strip()

    if not user_id:
        raise HTTPException(status_code=400, detail="user_id is required")
    if not source_id:
        raise HTTPException(status_code=400, detail="source_id is required")
    if not workspace_path:
        raise HTTPException(status_code=400, detail="workspace_path is required")

    try:
        workspace.ensure_user_workspace(user_id)
        local_file = workspace.resolve_user_virtual_path(user_id, workspace_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not local_file.exists():
        raise HTTPException(status_code=404, detail="workspace file not found")
    if not local_file.is_file():
        raise HTTPException(status_code=400, detail="workspace_path must be a file")

    normalized_target_dir = target_dir.strip().strip("/")
    remote_relative_path = (
        f"{normalized_target_dir}/{local_file.name}"
        if normalized_target_dir
        else local_file.name
    )

    try:
        result = upload_dataspace_source_file(
            source_id,
            relative_path=remote_relative_path,
            local_path=local_file,
        )
    except DataspaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception(
            "failed to upload workspace file to dataspace user_id=%s source_id=%s workspace_path=%s target_dir=%s",
            user_id,
            source_id,
            workspace_path,
            target_dir,
        )
        raise HTTPException(
            status_code=500,
            detail="failed to upload workspace file to dataspace",
        )

    return {
        "code": 200,
        "result": {
            "user_id": user_id,
            "source_id": source_id,
            "workspace_path": workspace.to_user_relative_path(user_id, workspace_path),
            "target_dir": f"/{normalized_target_dir}" if normalized_target_dir else "",
            "uploaded": result,
        },
    }


@router.post("/dataspace/source/workspace/path/upload")
async def batch_upload_workspace_paths_to_dataspace_api(req: BatchUploadWorkspacePathsToDataspaceRequest):
    workspace = WorkspaceManager()
    user_id = req.user_id.strip()
    source_id = req.source_id.strip()
    target_dir = req.target_dir.strip().strip("/")

    if not user_id:
        raise HTTPException(status_code=400, detail="user_id is required")
    if not source_id:
        raise HTTPException(status_code=400, detail="source_id is required")

    try:
        workspace.ensure_user_workspace(user_id)
        upload_files = _iter_user_workspace_upload_files(workspace, user_id, req.workspace_paths)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    uploaded: list[dict[str, object]] = []
    failed: list[dict[str, object]] = []
    for local_file, workspace_relative_path in upload_files:
        remote_relative_path = (
            f"{target_dir}/{workspace_relative_path}"
            if target_dir
            else workspace_relative_path
        )
        try:
            result = upload_dataspace_source_file(
                source_id,
                relative_path=remote_relative_path,
                local_path=local_file,
            )
        except DataspaceError as exc:
            failed.append({
                "workspace_path": f"/{workspace_relative_path}",
                "target_path": f"/{remote_relative_path}",
                "detail": str(exc),
            })
        except Exception:
            log.exception(
                "failed to batch upload workspace path to dataspace user_id=%s source_id=%s workspace_path=%s target_dir=%s",
                user_id,
                source_id,
                workspace_relative_path,
                target_dir,
            )
            failed.append({
                "workspace_path": f"/{workspace_relative_path}",
                "target_path": f"/{remote_relative_path}",
                "detail": "failed to upload workspace file to dataspace",
            })
        else:
            uploaded.append({
                "workspace_path": f"/{workspace_relative_path}",
                "target_path": f"/{remote_relative_path}",
                "uploaded": result,
            })

    return {
        "code": 200,
        "result": {
            "user_id": user_id,
            "source_id": source_id,
            "target_dir": f"/{target_dir}" if target_dir else "",
            "uploaded": uploaded,
            "failed": failed,
            "total": len(upload_files),
        },
    }


@router.post("/datasource/catalog/list")
async def list_datasource_catalog_api():
    try:
        items = list_datasource_catalog()
    except Exception:
        log.exception("failed to list datasource catalog")
        raise HTTPException(status_code=500, detail="failed to list datasource catalog")

    return {
        "code": 200,
        "result": {
            "items": items,
        },
    }


@router.post("/datasource/catalog/detail")
async def get_datasource_catalog_detail_api(req: DatasourceCatalogDetailRequest):
    try:
        item = get_datasource_catalog_detail(req.type_code)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to get datasource catalog detail type_code=%s", req.type_code)
        raise HTTPException(status_code=500, detail="failed to get datasource catalog detail")

    return {
        "code": 200,
        "result": {
            "catalog": item,
        },
    }
