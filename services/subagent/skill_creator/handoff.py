from __future__ import annotations

from typing import Any

from agents.subagent.skill_creator.prompt import (
    SKILL_CREATOR_ROUTE_MARKER,
    is_skill_creator_route_marker,
    strip_route_marker,
)


def build_skill_creator_handoff_message(
    skill_creator_text: str,
    thread_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, str]:
    """Build a handoff message that instructs the main agent to use the official
    piflow-skill-generator unified entrypoint, then auto-replace any
    ``missing_operator_stop`` placeholders with the newly generated skill.
    """
    thread_clause = f" --thread-id {thread_id}" if thread_id else ""
    user_clause = f" --user-id {user_id}" if user_id else ""
    return {
        "role": "system",
        "content": (
            "当前父线程可参考的 skill 创建收集结果如下：\n"
            f"{skill_creator_text}\n\n"
            "spec 收集阶段已经完成。请务必使用 PiFlow 官方 skill 生成器统一入口完成创建，不要手写 SKILL.md / skill.json / scripts。正确步骤为：\n"
            f"1. 基于收集结果组装一份完整的 skill spec JSON（字段包括 name、name_zh、description、version、tag、input_params、output_params、script、dependencies 等，script 必须包含 path 和 content 或 source），写入 artifacts/<skill_name>_spec.json。\n"
            f"2. 执行 Shell 命令：python skills/piflow-skill-generator/scripts/generate_piflow_skill.py --spec artifacts/<skill_name>_spec.json --output-root skills/generated --overwrite{thread_clause}{user_clause}\n"
            "3. 统一入口会自动完成：规范化 spec、校验 SKILL.md + skill.json + scripts、写入 skills/generated/<skill_name>/、更新 docs/skill分类.txt、同步 storage/skills 图标、写入 dag_skills 数据库、写入 generating_skills 临时库。\n"
            "4. 命令 exit_code=0 后，skill 创建才算完成。如果执行失败，读取 stderr 中的错误信息修正 spec 后重试。\n"
            "不要直接用 write_file 创建 skill 目录下的任何文件——那会绕过校验、分类注册、数据库入库等必要环节。\n\n"
            "【生成完成后的自动续规划步骤——必须执行】\n"
            "生成器命令成功后，不要停下来询问用户是否重新生成 DAG。立即执行以下自动续规划：\n"
            "a. 列出 skills/generated/ 下所有子目录名，这是当前全部已生成 Skill 列表。\n"
            "b. 从父对话上下文提取之前规划的 DAG 中所有 missing_operator_stop 节点，读取其 expected_skill 字段。\n"
            "c. 逐一检查：如果某个 missing_operator_stop 的 expected_skill 在 skills/generated/ 目录中已存在（目录名与之相同），则：\n"
            "   - 把该节点的 operator 改为新 Skill 的目录名；\n"
            "   - read_file 读取该 Skill 的 SKILL.md，按其真实 input_params / output_params 重建节点参数（上游引用保持不变）；\n"
            "   - 删除 expected_skill / capability / reason 三个占位字段；\n"
            "d. 如果所有 missing_operator_stop 都被替换，移除 DAG 顶层 workflow_status；如果还有剩余占位节点，更新 missing_skill_count。\n"
            "e. 直接输出替换后的完整 DAG JSON 和引导语，告诉用户已用新生成的算子补齐了缺失节点。\n\n"
            "只有当 skills/generated/ 下确实没有匹配 expected_skill 的目录时，才停下来询问用户是否重新规划 DAG。\n"
            "不要再次输出 skill creator 路由标记。\n"
            "不要提及 subagent、隐藏路由或内部 handoff 过程。\n"
            "如果关键信息仍然缺失，继续向用户追问或明确说明当前还不能创建 skill。"
        ),
    }


def resolve_handoff_final_answer(candidate_text: str, fallback_text: str) -> str:
    if is_skill_creator_route_marker(candidate_text):
        return fallback_text
    sanitized = strip_route_marker(candidate_text)
    return sanitized if sanitized else fallback_text


def is_skill_creator_route_prefix(candidate_text: str | None) -> bool:
    if candidate_text is None:
        return False

    text = str(candidate_text).strip()
    if not text:
        return False

    if SKILL_CREATOR_ROUTE_MARKER in text:
        return True

    for i in range(1, len(SKILL_CREATOR_ROUTE_MARKER)):
        if text.endswith(SKILL_CREATOR_ROUTE_MARKER[:i]):
            return True

    return False


def coerce_subagent_event_to_agent_event(
    event: dict[str, Any],
    *,
    preview_text: callable,
) -> dict[str, Any] | None:
    event_type = str(event.get("type") or "")
    task_name = str(event.get("task_name") or "subagent")

    if event_type == "subagent_event":
        nodes = event.get("nodes") if isinstance(event.get("nodes"), list) else []
        tool_calls = event.get("tool_calls") if isinstance(event.get("tool_calls"), list) else []
        preview = event.get("preview")
        return {
            "type": "agent_event",
            "request_id": event.get("request_id"),
            "index": event.get("index"),
            "nodes": [task_name, *nodes] if task_name not in nodes else nodes,
            "message_types": event.get("message_types") if isinstance(event.get("message_types"), list) else [],
            "tool_calls": tool_calls,
            "preview": preview_text(preview or task_name),
        }

    if event_type == "subagent_status":
        stage = str(event.get("stage") or "running")
        return {
            "type": "agent_event",
            "request_id": event.get("request_id"),
            "index": event.get("index"),
            "nodes": [task_name, stage],
            "message_types": [],
            "tool_calls": [],
            "preview": f"{task_name}:{stage}",
        }

    if event_type == "subagent_reasoning_delta":
        return {
            "type": "agent_event",
            "request_id": event.get("request_id"),
            "index": event.get("index"),
            "nodes": [task_name, "reasoning"],
            "message_types": [],
            "tool_calls": [],
            "preview": f"{task_name}:reasoning",
        }

    if event_type == "subagent_message_delta":
        return {
            "type": "agent_event",
            "request_id": event.get("request_id"),
            "index": event.get("index"),
            "nodes": [task_name, "summarizing"],
            "message_types": [],
            "tool_calls": [],
            "preview": f"{task_name}:summarizing",
        }

    return event
