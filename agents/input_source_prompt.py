"""输入源目录提示词块。

目录数据来自 services.source_resolver.registry，新增数据源只扩展 registry，
不修改 prompts.py 中的规则文本。
"""

from services.source_resolver.registry import iter_enabled_sources
from services.source_resolver.schema import ResolvedSource, SourceManifest


def build_input_node_catalog_block() -> str:
    lines = [
        "# 输入源目录（系统提供，仅用于选择输入节点）",
        "",
        "| type | 触发语义 | 输入节点 | 数据源参数 | 路径/对象参数 | output 默认值 |",
        "|---|---|---|---|---|---|",
    ]
    for spec in iter_enabled_sources():
        lines.append(
            "| {type_code} | {keywords} | `{skill_name}` | {source_param} | `{path_param}` | {output_hint} |".format(
                type_code=spec.type_code,
                keywords=" / ".join(spec.keywords),
                skill_name=spec.skill_name,
                source_param=f"`{spec.source_param}`" if spec.source_param else "—",
                path_param=spec.path_param,
                output_hint=spec.output_hint,
            )
        )
    lines.extend(
        [
            "",
            "说明：",
            "- 提到“跨域”时必须选择 corpus 行，而不是 dataset 行。",
            "- `fork_stop` 属于内部流转节点，不在目录中，当前版本禁止在 DAG 的任何位置使用。",
            "- 目录只决定“用哪个节点、哪个参数承接数据源”，参数细节以对应 SKILL.md 为准。",
        ]
    )
    return "\n".join(lines).strip()


def render_input_source_facts(manifest: SourceManifest | None) -> str:
    """把请求级解析结果渲染为事实块；无事实时返回空串。"""
    if manifest is None or not manifest.items:
        return ""

    lines = [
        "【输入源事实】（系统提供，已校验，禁止改写）",
        f"status: {manifest.status}",
    ]

    for index, item in enumerate(manifest.items, start=1):
        if item.validated:
            lines.extend(_render_validated_item(index, item))
        elif item.candidates:
            lines.extend(_render_ambiguous_item(index, item))
        else:
            lines.append(f"{index}) type={item.type_code} | 未解析：{item.reason or '需要用户补充信息'}")

    lines.append(
        "规则: id 与路径原样使用；SKILL.md 参数名冲突时以 SKILL.md 为准；未解析或存在歧义时禁止猜测，必须向用户追问。"
    )
    return "\n".join(lines)


def _render_validated_item(index: int, item: ResolvedSource) -> list[str]:
    params = ", ".join(f'{key}="{value}"' for key, value in item.params.items())
    return [
        f"{index}) type={item.type_code} | {item.display_name}",
        f"   节点: {item.skill_name}",
        f"   params: {params}",
    ]


def _render_ambiguous_item(index: int, item: ResolvedSource) -> list[str]:
    candidates = []
    for candidate in item.candidates:
        label = candidate.display_name
        if candidate.source_id:
            label = f"{label}（{candidate.source_id}）"
        candidates.append(label)
    return [
        f"{index}) type={item.type_code} | 存在多个候选，禁止生成输入节点",
        f"   候选: {'; '.join(candidates)}",
        f"   追问: {item.reason or '需要用户确认具体数据源'}",
    ]
