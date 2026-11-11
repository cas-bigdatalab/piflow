"""Typed contracts for standalone molecular analysis."""
from __future__ import annotations

from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Preprocessing(Model):
    strip_salts: bool = False
    neutralize: bool = False
    canonical_tautomer: bool = False


class FileRequest(Model):
    path: str
    file_format: Optional[Literal["csv", "json"]] = None
    encoding: str = "utf-8-sig"
    delimiter: str = Field(default=",", min_length=1, max_length=1)
    records_path: Optional[str] = Field(default=None, description="JSON Pointer, e.g. /data/compounds; empty means root")


class StructureField(Model):
    name: str
    format: Literal["smiles", "inchi"]


class LoadRequest(FileRequest):
    structure_field: Optional[StructureField] = None
    fallback_field: Optional[StructureField] = None
    preprocessing: Preprocessing = Field(default_factory=Preprocessing)


class Condition(Model):
    id: str = Field(min_length=1, max_length=100)
    type: Literal["exact", "substructure", "superstructure", "similarity"]
    format: Literal["smiles", "inchi", "smarts", "motif"]
    value: str = Field(min_length=1, max_length=10000)
    threshold: float = Field(default=0.0, ge=0, le=1)
    include_chirality: bool = False
    use_chirality: bool = True
    ignore_stereochemistry: bool = False

    @model_validator(mode="after")
    def check_format(self) -> Condition:
        if self.type != "substructure" and self.format in ("smarts", "motif"):
            raise ValueError("Only substructure conditions accept SMARTS or motif names")
        if self.type != "similarity" and (self.threshold != 0 or self.include_chirality):
            raise ValueError("threshold/include_chirality apply only to similarity")
        if self.type != "exact" and self.ignore_stereochemistry:
            raise ValueError("ignore_stereochemistry applies only to exact matching")
        if self.type not in ("substructure", "superstructure") and not self.use_chirality:
            raise ValueError("use_chirality applies only to substructure/superstructure")
        return self


class Group(Model):
    op: Literal["and", "or", "not"]
    scope: Literal["record", "same_fragment"] = "record"
    args: list[Union[Condition, "Group"]] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_group(self) -> Group:
        if self.op == "not" and len(self.args) != 1:
            raise ValueError("NOT requires exactly one argument")
        if self.scope == "same_fragment":
            def positive_substructure(node: Union[Condition, Group]) -> bool:
                if isinstance(node, Condition):
                    return node.type == "substructure"
                return node.op in ("and", "or") and all(positive_substructure(a) for a in node.args)
            if not positive_substructure(self):
                raise ValueError("same_fragment accepts only substructure leaves and positive AND/OR groups; place NOT outside")
        return self


Group.model_rebuild()
Expression = Union[Condition, Group]


class SearchRequest(Model):
    dataset_id: str
    expression: Expression
    sort_by: Optional[str] = Field(default=None, description="Similarity condition ID, or row_order; required for multiple similarity conditions")
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class PatternRequest(Model):
    id: str = Field(min_length=1, max_length=100)
    format: Literal["smarts", "motif"] = "motif"
    value: str = Field(min_length=1, max_length=10000)


class Selection(Model):
    dataset_id: Optional[str] = None
    result_id: Optional[str] = None

    @model_validator(mode="after")
    def one_selection(self) -> Selection:
        if (self.dataset_id is None) == (self.result_id is None):
            raise ValueError("Specify exactly one of dataset_id and result_id")
        return self


class AnalysisRequest(Selection):
    patterns: Optional[list[PatternRequest]] = Field(default=None, max_length=64)
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class ExportRequest(Selection):
    output_path: str
    format: Literal["csv", "json"] = "csv"
    kind: Literal["records", "quality", "analysis"] = "records"
    patterns: Optional[list[PatternRequest]] = Field(default=None, max_length=64)
    overwrite: bool = False


class PatternInfo(Model):
    id: str
    aliases: list[str]
    smarts: str
    definition: str


class Inspection(Model):
    path: str
    fields: list[str]
    row_count: int
    samples: list[dict[str, Any]]
    structure_candidates: list[StructureField]


class Quality(Model):
    total_records: int
    valid_records: int
    missing_structures: int
    invalid_structures: int
    valid_fraction: float
    unique_structures: int
    duplicate_groups: int
    duplicate_records: int
    multi_fragment_records: int


class Metadata(Model):
    dataset_id: str
    source_path: str
    structure_field: StructureField
    fallback_field: Optional[StructureField]
    preprocessing: Preprocessing
    versions: dict[str, str]


class RecordResult(Model):
    record_id: str
    row_number: int
    source_line: Optional[int] = None
    attributes: dict[str, Any]
    structure_field: Optional[str]
    original_structure: Any = None
    canonical_smiles: Optional[str] = None
    status: Literal["valid", "missing", "invalid"]
    error: Optional[str] = None
    condition_matches: dict[str, bool] = Field(default_factory=dict)
    similarity_scores: dict[str, float] = Field(default_factory=dict)
    matched_fragments: dict[str, list[int]] = Field(default_factory=dict)
    descriptors: dict[str, Union[float, int]] = Field(default_factory=dict)
    motif_matches: dict[str, bool] = Field(default_factory=dict)
    fragment_count: int = 0
    analysis_error: Optional[str] = None


class LoadResult(Model):
    metadata: Metadata
    quality: Quality
    issue_preview: list[RecordResult]


class SearchResult(Model):
    metadata: Metadata
    result_id: str
    expression: Expression
    sort_by: str
    fingerprint: dict[str, Any]
    resolved_patterns: dict[str, str]
    total_hits: int
    limit: int
    offset: int
    records: list[RecordResult]


class NumericSummary(Model):
    count: int
    minimum: Optional[float]
    maximum: Optional[float]
    mean: Optional[float]
    median: Optional[float]


class MotifSummary(Model):
    pattern: PatternRequest
    smarts: str
    matched_records: int
    fraction_of_valid: float


class DuplicateGroup(Model):
    canonical_smiles: str
    record_ids: list[str]
    count: int
    truncated: bool


class AnalysisSummary(Model):
    quality: Quality
    descriptors: dict[str, NumericSummary]
    motifs: list[MotifSummary]
    duplicate_group_preview: list[DuplicateGroup]
    descriptor_failures: int = 0


class AnalysisResult(Model):
    metadata: Metadata
    result_id: Optional[str]
    summary: AnalysisSummary
    total_records: int
    limit: int
    offset: int
    records: list[RecordResult]


class ExportResult(Model):
    metadata: Metadata
    output_path: str
    format: str
    kind: str
    exported_records: int
    summary: Optional[AnalysisSummary] = None


class ReleaseResult(Model):
    dataset_id: str
    released_results: int

