import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from security.auth_dependency import get_current_user
from services.dataset_service import (
    delete_dataset,
    get_dataset_detail,
    list_dataset_files,
    list_dataset_files_by_cstr,
    list_datasets,
    preview_dataset_file,
    preview_dataset_file_content,
    DatasetPreviewTooLargeError,
    DatasetPreviewUnsupportedError,
)

log = logging.getLogger("flow.api")
router = APIRouter(tags=["Datasets"])


@router.get("/dataset.files", tags=["Dataset Files"])
async def get_dataset_files_api(
    cstr: str = Query(..., description="数据集 CSTR"),
):
    try:
        data = list_dataset_files_by_cstr(cstr)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to list RustFS dataset files cstr=%s", cstr)
        raise HTTPException(status_code=500, detail="failed to list dataset files")

    return {
        "code": 200,
        "message": "OK",
        "data": data,
        "timestamp": int(datetime.now().timestamp() * 1000),
    }


@router.get("/datasets/delete/{cstr}", include_in_schema=False)
async def delete_dataset_api(
    cstr: str,
    current_user=Depends(get_current_user),
):
    """测试清理用：删除数据集记录、workspace/dataset 实体文件与 RustFS 对象。"""
    try:
        result = delete_dataset(cstr)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to delete dataset cstr=%s", cstr)
        raise HTTPException(status_code=500, detail="failed to delete dataset")

    return {"code": 200, "message": "OK", "result": result}


@router.get("/datasets/list")
async def list_datasets_api(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str = Query("", description="关键词，模糊匹配标题、CSTR 和来源"),
    keywords: str = Query("", description="关键词别名，模糊匹配标题、CSTR 和来源"),
    field: str = Query("", description="领域，精确匹配"),
    corpusType: str = Query("", description="语料类型，精确匹配"),
    title: str = Query("", description="标题关键字，模糊匹配"),
    publisher: str = Query("", description="发布方，精确匹配"),
    source: str = Query("", description="来源，精确匹配"),
    type: str = Query("", description="类型，精确匹配"),
    current_user=Depends(get_current_user),
):
    try:
        result = list_datasets(
            page=page,
            page_size=page_size,
            keyword=keyword or keywords,
            field=field,
            corpus_type=corpusType,
            title=title,
            publisher=publisher,
            source=source,
            dataset_type=type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to list datasets page=%s page_size=%s", page, page_size)
        raise HTTPException(status_code=500, detail="failed to list datasets")

    return {"code": 200, "result": result}


@router.get("/datasets/files")
async def list_dataset_files_api(
    dir_path: str = Query("", description="子目录路径，如 /outputs；为空列顶层"),
    current_user=Depends(get_current_user),
):
    try:
        result = list_dataset_files(dir_path=dir_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to list dataset files dir_path=%s", dir_path)
        raise HTTPException(status_code=500, detail="failed to list dataset files")

    return {"code": 200, "result": result}


@router.get("/datasets/detail/{cstr}")
async def get_dataset_detail_api(
    cstr: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_dataset_detail(cstr)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to get dataset detail cstr=%s", cstr)
        raise HTTPException(status_code=500, detail="failed to get dataset detail")

    return {"code": 200, "result": {"dataset": result}}


@router.get("/datasets/preview/{cstr}", include_in_schema=False)
@router.get("/datasets/preview/cstr={cstr}")
async def preview_dataset_api(
    cstr: str,
    fileld: str | None = Query(
        default=None,
        description="目录节点 fileId；为空时查询数据集文件根目录",
    ),
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(20, ge=1, le=100, description="每页节点数"),
    current_user=Depends(get_current_user),
):
    try:
        result = preview_dataset_file(cstr, fileld=fileld, page=page, page_size=page_size)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to preview dataset file cstr=%s", cstr)
        raise HTTPException(status_code=500, detail="failed to preview dataset file")

    return {"code": 200, "result": result}


@router.get("/datasets/preview/{cstr}/file", include_in_schema=False)
@router.get("/datasets/preview/cstr={cstr}/file")
async def preview_dataset_file_content_api(
    cstr: str,
    fileld: str = Query(..., description="目录预览返回的文件节点 fileId"),
    limit: int = Query(20, ge=1, le=100, description="最大预览记录数，默认 20，最大 100"),
    current_user=Depends(get_current_user),
):
    try:
        result = preview_dataset_file_content(cstr, fileld=fileld, limit=limit)
    except DatasetPreviewTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except DatasetPreviewUnsupportedError as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        log.exception("failed to preview dataset file content cstr=%s", cstr)
        raise HTTPException(status_code=500, detail="failed to preview dataset file content")

    return {"code": 200, "result": result}
