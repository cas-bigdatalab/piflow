"""智能体可见的化工检索请求模型（平铺条件 + 固定两层结构）。

设计约束（与化工业务方确认）：
- 只支持平铺的单个条件，使用 AND / OR / NOT 组合，不支持任意多级嵌套；
- 结构筛选固定为“一个正向组 + 一个可选排除组”，排除组整体取反；
- 排除条件只允许 substructure 模式（SMILES / SMARTS）；
- 相似度阈值统一为 0-100 的百分比整数，并且在 similarity 模式下必须显式传入。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

StructureMode = Literal["substructure", "superstructure", "similarity"]
StructureFormat = Literal["smiles", "smarts"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IncludeStructure(_Model):
    """PubChem 正向结构条件，支持三种模式。"""

    mode: StructureMode = Field(
        description=(
            "结构匹配模式：substructure=子结构（数据库化合物包含该结构）；"
            "superstructure=超结构（该结构包含数据库化合物）；"
            "similarity=2D 相似度"
        )
    )
    format: StructureFormat = Field(
        default="smiles",
        description="结构输入格式；smarts 仅限 substructure 模式，其余模式只能用 smiles",
    )
    value: str = Field(
        min_length=1,
        max_length=10000,
        description="单个 SMILES 或 SMARTS 字符串，不能是化合物名称、CID 或 InChI，不能包含空格",
    )
    threshold: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description="相似度阈值百分比，取值范围 0-100（整数）；仅 similarity 模式使用，且该模式必须传入",
    )

    @model_validator(mode="after")
    def check(self) -> "IncludeStructure":
        value = self.value.strip()
        if not value:
            raise ValueError("结构值不能为空")
        if any(ch.isspace() for ch in value):
            raise ValueError("结构值必须是单个 SMILES/SMARTS 字符串，不能包含空格或名称注释")
        self.value = value
        if self.format == "smarts" and self.mode != "substructure":
            raise ValueError("PubChem 仅在 substructure 模式下接受 SMARTS，请改用 SMILES")
        if self.mode == "similarity":
            if self.threshold is None:
                raise ValueError("similarity 模式必须传入 threshold（0-100 的百分比整数）")
        elif self.threshold is not None:
            raise ValueError("threshold 仅用于 similarity 模式")
        return self


class ExcludeStructure(_Model):
    """PubChem 排除结构条件，固定为 substructure 模式。"""

    format: StructureFormat = Field(
        default="smiles",
        description="结构输入格式，支持 smiles 或 smarts",
    )
    value: str = Field(
        min_length=1,
        max_length=10000,
        description="单个 SMILES 或 SMARTS 字符串（排除包含该子结构的化合物），不能包含空格",
    )

    @model_validator(mode="after")
    def check(self) -> "ExcludeStructure":
        value = self.value.strip()
        if not value:
            raise ValueError("排除结构值不能为空")
        if any(ch.isspace() for ch in value):
            raise ValueError("排除结构值必须是单个 SMILES/SMARTS 字符串，不能包含空格或名称注释")
        self.value = value
        return self


class NumericRange(_Model):
    """闭区间数值范围，min 与 max 均包含在内。"""

    min: float = Field(description="区间下界（包含）")
    max: float = Field(description="区间上界（包含）")

    @model_validator(mode="after")
    def order(self) -> "NumericRange":
        if self.min > self.max:
            raise ValueError("数值范围要求 min <= max，两端均为闭区间")
        return self


class PubChemDownloadRequest(_Model):
    include_structures: list[IncludeStructure] = Field(
        default_factory=list,
        max_length=8,
        description="正向结构条件列表，最多 8 个；多个条件按 include_combine 组合",
    )
    include_combine: Literal["and", "or"] = Field(
        default="and",
        description="正向结构条件之间的关系：and=全部满足；or=满足任意一个",
    )
    exclude_structures: list[ExcludeStructure] = Field(
        default_factory=list,
        max_length=8,
        description="排除结构条件列表，最多 8 个，多个条件取并集后整体排除（NOT）；仅支持子结构匹配",
    )
    filters: dict[str, NumericRange] = Field(
        default_factory=dict,
        description=(
            "数值属性过滤，键为 PubChem 字段名（如 MolecularWeight、XLogP、TPSA、"
            "HBondDonorCount、HeavyAtomCount、Charge 等），值为 {min, max} 闭区间"
        ),
    )
    properties: list[str] | None = Field(
        default=None,
        max_length=48,
        description="需要导出的 PubChem 属性名列表；不传则使用默认属性集合",
    )
    max_records: int | None = Field(
        default=10000,
        ge=1,
        le=1000000,
        description="最多导出记录条数；不传表示不限制（仍受 candidate_limit 约束）",
    )
    candidate_limit: int = Field(
        default=100000,
        ge=1,
        le=1000000,
        description="候选集上限；结构搜索返回的 CID 超过该值会截断",
    )
    allow_partial: bool = Field(
        default=False,
        description="候选集被截断或结果不完整时是否允许返回部分数据；默认 false 会直接报错",
    )
    output_filename: str | None = Field(
        default=None,
        description="可选输出文件名（不含目录），不传则自动生成",
    )

    @model_validator(mode="after")
    def check(self) -> "PubChemDownloadRequest":
        if not self.include_structures and not self.filters:
            raise ValueError("请至少提供一个正向结构条件或一个数值属性范围")
        if self.properties is not None:
            duplicates = {name for name in self.properties if self.properties.count(name) > 1}
            if duplicates:
                raise ValueError(f"导出属性不能重复: {sorted(duplicates)}")
        return self


class MoleculeSearchRequest(_Model):
    dataset_path: str = Field(
        description="workspace 相对路径，指向待筛选的 CSV/JSON 文件，例如 dataset/compounds_1000.csv",
    )
    include_motifs: list[str] = Field(
        default_factory=list,
        max_length=64,
        description=(
            "正向内置官能团名称，如 benzene_ring / carboxyl / carboxylic_acid / carboxylate / ester / "
            "amide / hydroxyl / nitro / cyano / halogen"
        ),
    )
    include_smarts: list[str] = Field(
        default_factory=list,
        max_length=64,
        description="正向 SMARTS 子结构条件列表",
    )
    include_smiles: list[str] = Field(
        default_factory=list,
        max_length=64,
        description="正向 SMILES 子结构条件列表（按子结构匹配，非精确匹配）",
    )
    include_logic: Literal["and", "or"] = Field(
        default="and",
        description="正向子结构条件之间的关系：and=全部满足；or=满足任意一个",
    )
    same_fragment: bool = Field(
        default=True,
        description="正向子结构条件是否必须落在同一个分子片段上（多片段盐/混合物常用 true）",
    )
    exclude_motifs: list[str] = Field(
        default_factory=list,
        max_length=64,
        description="排除的内置官能团名称，命中任意一个即排除该记录",
    )
    exclude_smarts: list[str] = Field(
        default_factory=list,
        max_length=64,
        description="排除的 SMARTS 子结构列表，命中任意一个即排除该记录",
    )
    exclude_smiles: list[str] = Field(
        default_factory=list,
        max_length=64,
        description="排除的 SMILES 子结构列表，命中任意一个即排除该记录",
    )
    exact_smiles: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="精确结构匹配的 SMILES 列表（按规范化结构比较，不做子结构匹配）",
    )
    similarity_smiles: str | None = Field(
        default=None,
        description="相似度检索的参考 SMILES；传入时必须同时传入 similarity_threshold",
    )
    similarity_threshold: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description="相似度阈值百分比，取值范围 0-100（整数，Tanimoto 相似度 >= 该值）",
    )
    structure_field: str | None = Field(
        default=None,
        description="结构列名，不传时自动识别 smiles / inchi 列；文件里有多列结构时需要显式指定",
    )
    analyze: bool = Field(
        default=True,
        description="是否同时计算描述符与官能团统计（分子量、logP、TPSA、命中数等）",
    )
    output_format: Literal["csv", "json"] = Field(
        default="csv",
        description="导出文件格式",
    )

    @model_validator(mode="after")
    def check(self) -> "MoleculeSearchRequest":
        positive = (
            len(self.include_motifs)
            + len(self.include_smarts)
            + len(self.include_smiles)
            + len(self.exact_smiles)
            + (1 if self.similarity_smiles else 0)
        )
        if positive == 0:
            raise ValueError("请至少提供一个正向筛选条件（include_*、exact_smiles 或 similarity_smiles）")
        if self.similarity_smiles is not None:
            if self.similarity_threshold is None:
                raise ValueError("传入 similarity_smiles 时必须传入 similarity_threshold（0-100 的百分比整数）")
            if not self.similarity_smiles.strip():
                raise ValueError("similarity_smiles 不能为空")
        elif self.similarity_threshold is not None:
            raise ValueError("similarity_threshold 仅在传入 similarity_smiles 时可用")
        return self
