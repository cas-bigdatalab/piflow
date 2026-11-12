"""Validated extraction requests. Structures can never be resolved by name."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from rdkit import Chem, rdBase

from .fields import DEFAULT_PROPERTIES, EXPORT_PROPERTIES, FILTER_FIELDS


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class NumericRange(Model):
    min: float
    max: float

    @model_validator(mode="after")
    def order(self):
        if self.min > self.max:
            raise ValueError("Range min must be <= max; both endpoints are inclusive")
        return self

    def matches(self, value):
        if value is None or isinstance(value, bool):
            return False
        try:
            number = Decimal(str(value))
            return number.is_finite() and Decimal(str(self.min)) <= number <= Decimal(str(self.max))
        except Exception:
            return False


class StructureOptions(Model):
    match_isotopes: bool = False
    match_charges: bool = False
    rings_not_embedded: bool = False
    single_double_match_aromatic: bool = True
    chains_match_rings: bool = True
    strip_hydrogen: bool = False
    stereo: Literal["ignore", "exact", "relative", "nonconflicting"] = "ignore"

    def api_parameters(self):
        return {
            "MatchIsotopes": str(self.match_isotopes).lower(),
            "MatchCharges": str(self.match_charges).lower(),
            "RingsNotEmbedded": str(self.rings_not_embedded).lower(),
            "SingleDoubleMatchAromatic": str(self.single_double_match_aromatic).lower(),
            "ChainsMatchRings": str(self.chains_match_rings).lower(),
            "StripHydrogen": str(self.strip_hydrogen).lower(),
            "Stereo": self.stereo,
        }


class StructureQuery(Model):
    mode: Literal["substructure", "superstructure", "similarity"]
    format: Literal["smiles", "smarts"]
    value: str = Field(min_length=1, max_length=10000)
    threshold: int = Field(default=90, ge=0, le=100, strict=True)
    options: StructureOptions = Field(default_factory=StructureOptions)

    @model_validator(mode="after")
    def valid_structure(self):
        if self.mode != "substructure" and self.format != "smiles":
            raise ValueError("PubChem accepts SMARTS only for substructure search; provide SMILES for superstructure/similarity")
        if self.mode != "similarity" and self.threshold != 90:
            raise ValueError("threshold applies only to similarity; use an integer percentage 0..100")
        if self.mode == "similarity" and self.options != StructureOptions():
            raise ValueError("Structure matching options do not apply to PubChem similarity")
        self.value = self.value.strip()
        if not self.value or re.search(r"\s", self.value):
            raise ValueError("Provide a single SMILES/SMARTS string without names, annotations or internal whitespace")
        with rdBase.BlockLogs():
            if self.format == "smiles":
                params = Chem.SmilesParserParams()
                params.parseName = False
                params.allowCXSMILES = False
                molecule = Chem.MolFromSmiles(self.value, params)
            else:
                molecule = Chem.MolFromSmarts(self.value)
        if molecule is None or molecule.GetNumAtoms() == 0:
            raise ValueError(f"Invalid {self.format.upper()}; chemical names, CID and InChI are not accepted as structure input")
        return self


class DownloadQuery(Model):
    structures: list[StructureQuery] = Field(default_factory=list, max_length=8)
    combine: Literal["and", "or"] = "and"
    filters: dict[str, NumericRange] = Field(default_factory=dict)
    properties: list[str] = Field(default_factory=lambda: DEFAULT_PROPERTIES.copy(), max_length=48)
    max_records: Optional[int] = Field(default=10000, ge=1, le=1000000, strict=True)
    candidate_limit: int = Field(default=100000, ge=1, le=1000000, strict=True)
    allow_partial: bool = False

    @model_validator(mode="after")
    def check_request(self):
        if not self.structures and not self.filters:
            raise ValueError("Specify at least one structure or numeric property range")
        unknown = set(self.filters) - set(FILTER_FIELDS)
        if unknown:
            raise ValueError(f"Unsupported range fields: {sorted(unknown)}; run fields for supported names")
        unknown_properties = set(self.properties) - set(EXPORT_PROPERTIES)
        if unknown_properties:
            raise ValueError(f"Unsupported export properties: {sorted(unknown_properties)}")
        if len(self.properties) != len(set(self.properties)):
            raise ValueError("Export properties must be unique")
        for name, bounds in self.filters.items():
            if FILTER_FIELDS[name][1] and (not bounds.min.is_integer() or not bounds.max.is_integer()):
                raise ValueError(f"{name} requires integer bounds")
            if name not in ("Charge", "XLogP") and bounds.min < 0:
                raise ValueError(f"{name} cannot have a negative lower bound")
        return self

    def columns(self):
        return list(dict.fromkeys(["CID", "SMILES", *self.properties, *self.filters, "PubChemURL"]))

    def limit_metadata(self):
        defaulted = "max_records" not in self.model_fields_set
        return {
            "max_records": self.max_records,
            "max_records_source": "default" if defaulted else "explicit",
            "record_limit_notice": "未指定下载数量，本次默认最多下载 10000 条；实际导出条数以执行结果为准。" if defaulted else None,
        }

    def entrez_term(self):
        def number(value):
            return format(Decimal(str(value)), "f")
        return " AND ".join(f"({number(bounds.min)}:{number(bounds.max)}[{FILTER_FIELDS[name][0]}])" for name, bounds in self.filters.items())

    def plan(self):
        return {
            "source": "PubChem Compound",
            "structure_endpoints": [f"compound/{'fastsimilarity_2d' if s.mode == 'similarity' else 'fast' + s.mode}/{s.format}/cids/JSON" for s in self.structures],
            "entrez_term": self.entrez_term() or None,
            "combine": self.combine,
            "columns": self.columns(),
            **self.limit_metadata(),
            "candidate_limit": self.candidate_limit,
            "similarity": "PubChem 2D fingerprint Tanimoto; integer percentage threshold; API does not return per-hit scores",
        }
