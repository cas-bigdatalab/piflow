"""输入源类型目录。

新增数据源时只扩展本文件，不修改 planner 的主提示词。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SourceTypeSpec:
    """一种数据源类型到 DAG 输入节点的映射。"""

    type_code: str
    skill_name: str
    keywords: tuple[str, ...]
    source_param: str | None
    path_param: str
    output_hint: str
    enabled: bool = True


SOURCE_TYPE_CATALOG: tuple[SourceTypeSpec, ...] = (
    SourceTypeSpec(
        type_code="local",
        skill_name="source_stop",
        keywords=("本地文件", "上传文件"),
        source_param=None,
        path_param="file_path",
        output_hint="输入文件名",
    ),
    SourceTypeSpec(
        type_code="dataspace",
        skill_name="dataspace_file_source_stop",
        keywords=("数据空间", "dataspace"),
        source_param="datasource_id",
        path_param="input_file_path",
        output_hint="输入文件名",
    ),
    SourceTypeSpec(
        type_code="dataset",
        skill_name="dataset_stop",
        keywords=("数据集",),
        source_param=None,
        path_param="dataset_path",
        output_hint="与 dataset_path 一致",
    ),
    SourceTypeSpec(
        type_code="corpus",
        skill_name="corpus_dataset_source_stop",
        keywords=("跨域", "corpus"),
        source_param="dataset_id",
        path_param="fileName",
        output_hint="输入文件名",
    ),
    SourceTypeSpec(
        type_code="s3",
        skill_name="s3_file_source_stop",
        keywords=("S3", "对象存储", "桶"),
        source_param="source_id",
        path_param="input_file_path",
        output_hint="输入文件名",
    ),
    SourceTypeSpec(
        type_code="mysql",
        skill_name="mysql_source_stop",
        keywords=("MySQL", "库表"),
        source_param="source_id",
        path_param="table_name",
        output_hint="文件名.csv",
    ),
)


def iter_enabled_sources() -> tuple[SourceTypeSpec, ...]:
    return tuple(spec for spec in SOURCE_TYPE_CATALOG if spec.enabled)
