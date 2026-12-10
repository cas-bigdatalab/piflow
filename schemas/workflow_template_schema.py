from typing import Optional

from pydantic import BaseModel


class WorkflowTemplateCreateRequest(BaseModel):
    template_name: str
    description: str = ""
    dag_task_id: str = ""
    template_json: dict
    disciplinary_field: Optional[str] = "基础"
    tags: Optional[list] = None
    version: str = "1.0.0"
    db_id: Optional[int] = None
    doc_path: Optional[str] = None
    doc_format: Optional[str] = "markdown"
