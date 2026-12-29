from fastapi import APIRouter, Depends, Body, File, UploadFile
from fastapi.responses import FileResponse

from schemas.dag.DagDefinition import DagDefinition
from security.auth_dependency import (
    get_current_user,
)
from services.dag_panel_service import get_user_dag_tasks, save_dag_panel, get_panel_dag_json, \
    get_skill_info_by_id, get_skill_info_detail, get_skill_file_content, save_skill_file_content, get_dag_skills_by_condition, create_dag_task, update_dag_task, remove_dag_task, \
    get_dag_json_by_message_id, remove_local_skill, enable_local_skill, download_skill_package, upload_skill_package, \
    dag_json_to_dsl, dsl_json_to_dag, get_task_thread_id, get_task_by_thread, get_panel_definition_id
from runtime.dag_manager import get_skill_type_counts

router = APIRouter()


@router.get("/dag/task/getTasks", tags=["DAG Tasks"])
async def get_tasks(
    current_user=Depends(get_current_user),
    page: int = 1,
    page_size: int = 20,
    keyword: str = None,
):
    try:
        result = get_user_dag_tasks(
            create_user_id=current_user["user_id"],
            page=page,
            page_size=page_size,
            keyword=keyword,
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/task/createTask", tags=["DAG Tasks"])
async def create_task(
    current_user=Depends(get_current_user),
    description: str = Body(None, description="任务描述"),
    message_id: str = Body(None, description="消息id（只有大模型生成的任务才有，否则为空）"),
    task_name: str = Body(None, description="任务名称"),
    thread_id: str = Body(None, description="关联的智能会话id（可选，先建会话再建任务时传入）"),
):
    try:
        result = create_dag_task(
            create_user_id=current_user["user_id"],
            description=description,
            message_id=message_id,
            task_name=task_name,
            thread_id=thread_id,
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.get("/dag/task/getThreadId", tags=["DAG Tasks"])
async def get_task_thread_id_api(
    current_user=Depends(get_current_user),
    dag_task_id: str = None,
):
    try:
        result = get_task_thread_id(dag_task_id)

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.get("/dag/task/getTaskByThread", tags=["DAG Tasks"])
async def get_task_by_thread_api(
    current_user=Depends(get_current_user),
    thread_id: str = None,
):
    try:
        result = get_task_by_thread(thread_id)

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/task/updateTask", tags=["DAG Tasks"])
async def update_task(
    current_user=Depends(get_current_user),
    dag_name: str = Body(None, description="任务名称"),
    dag_task_id: str = Body(None, description="任务id"),
    description: str = Body(None, description="任务描述"),
    message_id: str = Body(None, description="消息id（只有大模型生成的任务才有，否则为空）"),
):
    try:
        result = update_dag_task(
            create_user_id=current_user["user_id"],
            dag_name=dag_name,
            dag_task_id=dag_task_id,
            description=description,
            message_id=message_id,
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/task/deleteTask", tags=["DAG Tasks"])
async def delete_task(
    current_user=Depends(get_current_user),
    dag_task_id: str = Body(None, description="任务id"),
):
    try:
        result = remove_dag_task(
            create_user_id=current_user["user_id"],
            dag_task_id=dag_task_id,
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/panel/save", tags=["DAG Design"])
async def save_dag_panel_api(
    definition_json: DagDefinition,
    current_user=Depends(get_current_user),
):
    try:
        result = save_dag_panel(
            definition_json=definition_json.model_dump(),
            create_user_id=current_user["user_id"],
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }

@router.post("/dag/panel/getDSLJson", tags=["DAG Design"])
async def get_dag_Json_api(
    dag_task_id: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_panel_dag_json(
            create_user_id=current_user["user_id"],
            dag_task_id=dag_task_id,
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }

@router.get("/dag/panel/getDefinitionId", tags=["DAG Design"])
async def get_definition_id_api(
    dag_task_id: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_panel_definition_id(
            create_user_id=current_user["user_id"],
            dag_task_id=dag_task_id,
        )
        if result is None:
            return {
                "message": f"no current definition found: {dag_task_id}",
                "result": None,
                "code": 404,
            }
        return {
            "message": "success",
            "result": {"dag_task_id": dag_task_id, "definition_id": result},
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }

@router.get("/dag/skill/getSkillInfo", tags=["Skill Management"])
async def get_skill_info_api(
    skill_id: str,
    with_skill_json: bool = False,
    with_file_tree: bool = False,
    current_user=Depends(get_current_user),
):
    try:
        if with_skill_json or with_file_tree:
            detail = get_skill_info_detail(skill_id, with_skill_json, with_file_tree)
            if not detail.get("success"):
                return {"message": detail.get("message"), "result": None, "code": 500}
            return {"message": "success", "result": detail["data"], "code": 200}

        result = get_skill_info_by_id(skill_id)
        return {"message": "success", "result": result, "code": 200}
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.get("/dag/skill/getSkillFile", tags=["Skill Management"])
async def get_skill_file_api(
    skill_id: str,
    path: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_skill_file_content(skill_id, path)
        if not result.get("success"):
            return {
                "message": result.get("message", "get file failed"),
                "result": None,
                "code": 500,
            }
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/skill/saveSkillFile", tags=["Skill Management"])
async def save_skill_file_api(
    skill_id: str = Body(..., description="dag_skills表中的skill_id"),
    path: str = Body(..., description="基于工作区目录的相对文件路径"),
    content: str = Body(..., description="文件内容"),
    current_user=Depends(get_current_user),
):
    try:
        result = save_skill_file_content(skill_id, path, content)
        if not result.get("success"):
            return {
                "message": result.get("message", "save failed"),
                "result": None,
                "code": 500,
            }
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.get("/dag/skill/listSkills", tags=["Skill Management"])
async def list_skills_api(
    current_user=Depends(get_current_user),
    page: int = None,
    page_size: int = None,
    keyword: str = None,
    skill_type: str = None,
    version: str = None,
    disciplinary_field: str = None,
    publisher: str = None,
    is_type_filter: bool = True,
    include_placeholder: bool = False,
):
    try:
        user_id = current_user["user_id"]

        result = get_dag_skills_by_condition(
            page=page,
            page_size=page_size,
            keyword=keyword,
            skill_type=skill_type,
            version=version,
            disciplinary_field=disciplinary_field,
            publisher=publisher,
            publisher_id=user_id if str(publisher or "").upper() == "PRIVATE" else None,
            is_type_filter=is_type_filter,
            exclude_skill_types=None if (include_placeholder or keyword) else ["占位"],
            exclude_skill_names=None if (include_placeholder or keyword) else ["missing_operator_stop"],
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.get("/dag/panel/getDSLJsonByMessageId", tags=["DAG Design"])
async def get_json_by_message_id(
    message_id: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_dag_json_by_message_id(
            create_user_id=current_user["user_id"],
            message_id=message_id,
        )

        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.get("/dag/skill/getSkillTypeCounts", tags=["Skill Management"])
async def get_skill_type_counts_api(
    publisher: str = None,
    current_user=Depends(get_current_user),
):
    try:
        data = get_skill_type_counts(
            exclude_skill_names=["missing_operator_stop"],
            publisher=publisher,
            publisher_id=current_user["user_id"] if str(publisher or "").upper() == "PRIVATE" else None,
        )
        return {
            "code": 200,
            "data": data,
            "total": len(data),
        }
    except Exception as e:
        return {
            "code": 500,
            "message": str(e),
        }


@router.post("/dag/skill/removeLocalSkill", tags=["Skill Management"])
async def remove_local_skill_api(
    skill_id: str = Body(..., description="dag_skills表中的skill_id"),
    current_user=Depends(get_current_user),
):
    try:
        result = remove_local_skill(skill_id)
        if not result.get("success"):
            return {
                "message": result.get("message", "remove failed"),
                "result": None,
                "code": 500,
            }
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/skill/enableLocalSkill", tags=["Skill Management"])
async def enable_local_skill_api(
    skill_id: str = Body(..., description="dag_skills表中的skill_id"),
    current_user=Depends(get_current_user),
):
    try:
        result = enable_local_skill(skill_id)
        if not result.get("success"):
            return {
                "message": result.get("message", "enable failed"),
                "result": None,
                "code": 500,
            }
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.get("/dag/skill/downloadSkillPackage", tags=["Skill Management"])
async def download_skill_package_api(
    skill_id: str,
    current_user=Depends(get_current_user),
):
    try:
        result = download_skill_package(skill_id)
        if not result.get("success"):
            return {
                "message": result.get("message", "download failed"),
                "result": None,
                "code": 500,
            }
        return FileResponse(
            path=result["zip_path"],
            filename=result["filename"],
            media_type="application/zip",
        )
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/skill/uploadPackage", tags=["Skill Management"])
async def upload_skill_package_api(
    file: UploadFile = File(..., description="skill zip压缩包"),
    current_user=Depends(get_current_user),
):
    try:
        file_bytes = await file.read()
        result = upload_skill_package(file_bytes, file.filename or "upload.zip", current_user["user_id"])
        if not result.get("success"):
            return {
                "message": result.get("message", "upload failed"),
                "result": None,
                "code": 500,
            }
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/panel/toDSLJson", tags=["DAG Design"])
async def to_dsl_json_api(
    dag_json: dict = Body(..., description="简易版 DAG JSON"),
    message_id: str = Body(None, description="消息id，可为空"),
    dag_task_id: str = Body(None, description="任务id，为空时后端自动生成"),
    current_user=Depends(get_current_user),
):
    try:
        result = dag_json_to_dsl(dag_json, message_id=message_id, dag_task_id=dag_task_id)
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }


@router.post("/dag/panel/toDagJson", tags=["DAG Design"])
async def to_dag_json_api(
    dsl_json: dict = Body(..., description="画板 DSL JSON"),
    current_user=Depends(get_current_user),
):
    try:
        result = dsl_json_to_dag(dsl_json)
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except Exception as e:
        return {
            "message": str(e),
            "result": None,
            "code": 500,
        }
