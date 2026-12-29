import json
from datetime import datetime
from zoneinfo import ZoneInfo


_LOG_EVENT_LABELS = {
    "FLOW_SUBMITTED": "流程已提交",
    "FLOW_STARTED": "流程开始执行",
    "FLOW_COMPLETED": "流程执行完成",
    "FLOW_FAILED": "流程执行失败",
    "FLOW_ABORTED": "流程已取消",
    "STOP_INITIALIZED": "已初始化",
    "STOP_STARTED": "开始执行",
    "STOP_COMPLETED": "执行完成",
    "STOP_FAILED": "执行失败",
}
_LOG_DISPLAY_ZONE = ZoneInfo("Asia/Shanghai")


def format_log_event_line(raw_line: str) -> str:
    try:
        record = json.loads(raw_line)
    except (TypeError, json.JSONDecodeError):
        return raw_line

    if not isinstance(record, dict):
        return raw_line

    raw_time = str(record.get("time") or "")
    try:
        display_time = datetime.fromisoformat(raw_time).astimezone(_LOG_DISPLAY_ZONE)
        time_text = display_time.strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        time_text = raw_time

    level = str(record.get("level") or "INFO").upper()
    event = str(record.get("event") or "")
    payload = record.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    stop_name = str(record.get("stop_name") or payload.get("stop_name") or "").strip()
    flow_name = str(payload.get("flow_name") or "").strip()
    label = _LOG_EVENT_LABELS.get(event, event or "运行事件")
    message = str(record.get("message") or "").strip()

    if stop_name:
        text = f"{time_text} [{level}] 节点「{stop_name}」{label}"
    elif flow_name:
        text = f"{time_text} [{level}] 流程「{flow_name}」{label}"
    else:
        text = f"{time_text} [{level}] {label}"
    if message:
        text += f"：{message}"
    return text
