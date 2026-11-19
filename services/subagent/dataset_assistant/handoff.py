from __future__ import annotations

import re
from typing import Any

from agents.subagent.dataset_assistant.prompt import (
    DATASET_ASSISTANT_ROUTE_MARKER,
    is_dataset_assistant_route_marker,
    strip_dataset_route_marker,
)
from tools.dataset_tools import list_dataset_filenames

# 数据集 / 数据源锚点：出现其中任一，才考虑路由
_DATASET_ANCHORS = (
    "数据集",
    "dataset",
    "数据文件",
    "data set",
    "datafile",
    "cstr",
    "数据源",
    "数据空间",
    "s3",
    "对象存储",
    "dataspace",
    "mysql",
    "bucket",
    "桶",
)
# 数据集标识锚点（如 CHEM-CORPUS-F068）
_DATASET_ID_PATTERN = re.compile(
    r"\b[a-z]{2,}-[a-z]{2,}-[a-z0-9]*\d[a-z0-9]*\b",
    re.IGNORECASE,
)
# 预览类动词
_PREVIEW_VERBS = ("预览", "展示", "看看", "查看", "看一下")
# 预览类名词
_PREVIEW_NOUNS = ("内容", "数据", "前几行", "样本", "结构", "字段", "列", "文件", "目录", "表")
# 信息型提问短语（短语级，避免“内容/有哪些”这类泛化词误伤 DAG 提问）
_INFO_PHRASES = (
    "包含哪些",
    "有哪些字段",
    "有什么内容",
    "有什么",
    "是什么数据",
    "大概是什么",
    "长什么样",
    "结构是什么",
    "有哪些数据集",
    "有哪些数据源",
    "都有哪些数据源",
    "有哪些文件",
    "有哪些目录",
    "有哪些表",
    "目录结构",
    "数据源列表",
    "详细信息",
    "详情",
)
# 疑问词与“数据集”之间允许插入修饰语：
# “目前都有哪些可用的化工数据集”“有哪些化学化工数据集”这类问句用连续子串匹配会漏报，
# 这里用有限窗口的正则兜底（窗口收紧，避免误吞 DAG 提问）。
_INFO_DATASET_PATTERNS = (
    re.compile(
        r"(有哪些|哪些|都有哪些|都有什么|有什么|有多少|多少个|列出|罗列|列一下)"
        r".{0,12}(数据集|数据文件)"
    ),
    re.compile(
        r"(数据集|数据文件).{0,12}(有哪些|哪些|都有什么|有什么|是什么|多少个)"
    ),
    re.compile(
        r"(有哪些|哪些|都有哪些|都有什么|有什么|多少个|列出|罗列|列一下)"
        r".{0,12}(数据源|数据空间|s3|对象存储|mysql|桶)"
    ),
    re.compile(
        r"(数据源|数据空间|s3|对象存储|mysql|桶).{0,12}"
        r"(有哪些|哪些|都有什么|有什么|是什么|多少个|文件|目录|表)"
    ),
)
# 处理类动作：出现即视为任务，不路由（DAG 规划优先）
_TASK_VETO = (
    "提取",
    "抽取",
    "转换",
    "转成",
    "转为",
    "生成",
    "计算",
    "分析",
    "聚类",
    "训练",
    "建模",
    "预测",
    "清洗",
    "处理",
    "导入",
    "导出",
    "保存",
    "写入",
    "画图",
    "可视化",
    "统计",
    "编排",
    "规划",
    "构建",
    "执行",
    "批量",
    "合并",
    "拆分",
    "去重",
    "关联",
)
# DAG 语境词：出现即视为在讨论流程，不路由
_DAG_VETO = (
    "dag",
    "节点",
    "参数",
    "算子",
    "流水线",
    "node_id",
    "skill_name",
)
# 明确指向输出产物的信号
_OUTPUT_SIGNALS = (
    "outputs/",
    "输出文件",
    "结果文件",
    "生成的文件",
    "artifact",
)


def build_dataset_assistant_handoff_message(dataset_text: str) -> dict[str, str]:
    return {
        "role": "system",
        "content": (
            "当前父线程可参考的数据集 / 数据源检索结果如下：\n"
            f"{dataset_text}\n\n"
            "数据集与数据源信息收集阶段已经完成。现在你必须基于上述结果继续响应用户：\n"
            "1. 如果用户只是想了解有哪些数据集、数据源，或查看目录/内容，直接用简洁的中文把结果整理回复给用户，不要输出 DAG JSON。\n"
            "2. 如果用户想使用某个数据集进行分析/处理，则在规划 DAG 时使用 `dataset_stop` 算子作为起始输入节点：`dataset_path` 必须使用上述结果中由数据集服务解析出的真实路径（原样复制，不要改写大小写或后缀），`output` 参数按 dataset_stop 元数据要求填写；之后按正常规则规划后续业务节点与输出节点。\n"
            "3. 如果用户想使用某个数据源中的文件进行分析/处理，按数据源类型选用对应输入节点，参数必须原样使用上述结果：\n"
            "   - S3：`s3_file_source_stop`，`source_id` + `input_file_path`；\n"
            "   - Dataspace：`dataspace_file_source_stop`，`datasource_id` 使用结果中的 `source_id`，`input_file_path` 使用结果中的相对路径；\n"
            "   - MySQL：`mysql_source_stop`，`source_id` + `table_name`。\n"
            "4. 禁止把上述结果中不存在的数据集 cstr、数据源 source_id、表名或路径写入 DAG；不要自行拼接 `<cstr>.<后缀>` 形式的路径。\n"
            "不要再次输出数据集助手路由标记。\n"
            "不要提及 subagent、隐藏路由或内部 handoff 过程。\n"
        ),
    }


def build_dataset_preview_reply(dataset_text: str) -> str:
    """把 subagent 的检索/预览结果整理成可直接返回给用户的最终答复。

    纯数据集/数据源信息提问不走 handoff，避免主 Agent 的 DAG 规划倾向把预览请求
    变成流水线编排。
    """
    cleaned = strip_dataset_route_marker(dataset_text or "").strip()
    if not cleaned:
        return "数据助手没有返回有效结果，请确认数据集或数据源名称后重试。"
    return cleaned


def resolve_dataset_handoff_final_answer(candidate_text: str, fallback_text: str) -> str:
    if is_dataset_assistant_route_marker(candidate_text):
        return fallback_text
    sanitized = strip_dataset_route_marker(candidate_text)
    return sanitized if sanitized else fallback_text


def is_dataset_assistant_route_prefix(candidate_text: str | None) -> bool:
    if candidate_text is None:
        return False

    text = str(candidate_text).strip()
    if not text:
        return False

    if DATASET_ASSISTANT_ROUTE_MARKER in text:
        return True

    for i in range(1, len(DATASET_ASSISTANT_ROUTE_MARKER)):
        if text.endswith(DATASET_ASSISTANT_ROUTE_MARKER[:i]):
            return True

    return False


def should_pre_route_dataset_intent(text: str | None) -> bool:
    """在调用主 Agent 之前做一次确定性的数据集意图预判。

    DAG 规划优先：只有「数据集锚点 + 信息型提问 + 无处理动作/DAG 语境」三者同时
    满足时才返回 True。宁可漏报（回退到正常 DAG 规划），也不误吞任务。
    """
    if not text:
        return False

    normalized = str(text).strip().lower()
    if not normalized:
        return False

    # 输出产物相关请求不路由
    if any(signal in normalized for signal in _OUTPUT_SIGNALS):
        return False

    # 处理类动作一票否决：属于任务，交给主 Agent 规划 DAG
    if any(keyword in normalized for keyword in _TASK_VETO):
        return False

    # DAG 语境一票否决：属于流程讨论，交给主 Agent
    if any(keyword in normalized for keyword in _DAG_VETO):
        return False

    filename_hit = any(
        name.lower() in normalized
        for name in list_dataset_filenames()
        if name
    )
    anchor_hit = (
        filename_hit
        or any(keyword in normalized for keyword in _DATASET_ANCHORS)
        or _DATASET_ID_PATTERN.search(normalized) is not None
    )

    # 没有数据集锚点且指向输出时，不路由
    if not anchor_hit and "输出" in normalized:
        return False

    preview_hit = (
        any(verb in normalized for verb in _PREVIEW_VERBS)
        and any(noun in normalized for noun in _PREVIEW_NOUNS)
    )
    info_hit = (
        any(phrase in normalized for phrase in _INFO_PHRASES)
        or ("有没有" in normalized and anchor_hit)
        or re.search(r"找.{0,8}数据集", normalized) is not None
        or any(pattern.search(normalized) for pattern in _INFO_DATASET_PATTERNS)
    )

    if preview_hit and (
        anchor_hit or ("数据" in normalized and "内容" in normalized)
    ):
        return True

    return info_hit and anchor_hit
