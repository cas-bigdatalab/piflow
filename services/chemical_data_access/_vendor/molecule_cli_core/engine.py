"""Stateful in-process engine. Molecule graphs are immutable and shared by duplicates."""
from __future__ import annotations

import csv
import functools
import json
import math
import os
import platform
import statistics
import threading
import time
import uuid
from itertools import islice
from collections import Counter
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Callable, Optional, Union

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdSubstructLibrary

from . import __version__
from .chemistry import DESCRIPTORS, PATTERNS, fingerprint_generator, parse_molecule, parse_pattern, structure_key
from .files import is_blank, read_records, structure_candidates
from .models import (
    AnalysisRequest, AnalysisResult, AnalysisSummary, Condition, DuplicateGroup,
    ExportRequest, ExportResult, Expression, FileRequest, Group, Inspection,
    LoadRequest, LoadResult, Metadata, MotifSummary, NumericSummary, PatternRequest,
    Quality, RecordResult, ReleaseResult, SearchRequest, SearchResult, Selection,
)


class OperationCancelled(Exception):
    """Cooperative cancellation at batch boundaries, without publishing partial state."""


class Control:
    def __init__(self, callback: Optional[Callable[[str], None]] = None):
        self.cancelled = threading.Event()
        self.callback = callback
        self._last_report = 0.0

    def check(self):
        if self.cancelled.is_set():
            raise OperationCancelled("Operation cancelled")

    def step(self, done: int, total: Optional[int], message: str):
        self.check()
        now = time.monotonic()
        if self.callback and (now - self._last_report >= 0.1 or done == total):
            self.callback(f"{message}: {done}/{total if total is not None else '?'}")
            self._last_report = now


def synchronized(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


@dataclass
class Row:
    attributes: dict[str, Any]
    row_number: int
    source_line: Optional[int]
    structure_field: Optional[str]
    original_structure: Any
    status: str
    error: Optional[str] = None
    mol_index: Optional[int] = None


@dataclass
class Dataset:
    metadata: Metadata
    rows: list[Row] = field(default_factory=list)
    molecules: list[Chem.Mol] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    exact: dict[str, int] = field(default_factory=dict)
    achiral_exact: dict[str, set[int]] = field(default_factory=dict)
    library: Any = field(default_factory=lambda: rdSubstructLibrary.SubstructLibrary(rdSubstructLibrary.CachedMolHolder(), rdSubstructLibrary.PatternHolder()))
    fingerprints: dict[bool, list] = field(default_factory=dict)
    descriptors: dict[int, dict[str, Union[float, int]]] = field(default_factory=dict)
    descriptor_errors: dict[int, str] = field(default_factory=dict)
    fragments: dict[int, tuple] = field(default_factory=dict)
    fragment_counts: list[int] = field(default_factory=list)
    search_keys: dict[str, str] = field(default_factory=dict)


@dataclass
class SearchState:
    result_id: str
    dataset_id: str
    expression: Expression
    sort_by: str
    row_indices: list[int]
    conditions: dict[str, set[int]]
    scores: dict[str, list[float]]
    fragment_evidence: dict[str, dict[int, list[int]]]
    resolved_patterns: dict[str, str]


def software_versions() -> dict[str, str]:
    result = {"molecule-search-cli": __version__, "python": platform.python_version(), "rdkit": rdBase.rdkitVersion}
    for package in ("pydantic",):
        try:
            result[package] = version(package)
        except PackageNotFoundError:
            result[package] = "not installed"
    return result


class Engine:
    def __init__(self):
        self.datasets: dict[str, Dataset] = {}
        self.results: dict[str, SearchState] = {}
        self._lock = threading.RLock()

    def inspect_dataset(self, request: FileRequest, control: Optional[Control] = None) -> Inspection:
        control = control or Control()
        control.check()
        path, fields, rows = read_records(request, lambda n, msg: control.step(n, None, msg))
        control.step(len(rows), len(rows), "Read records")
        return Inspection(path=str(path), fields=fields, row_count=len(rows), samples=[r for r, _ in rows[:5]], structure_candidates=structure_candidates(fields))

    @synchronized
    def load_dataset(self, request: LoadRequest, control: Optional[Control] = None) -> LoadResult:
        control = control or Control()
        control.check()
        path, fields, raw_rows = read_records(request, lambda n, msg: control.step(n, None, msg))
        primary = request.structure_field
        if primary is None:
            candidates = structure_candidates(fields)
            if len(candidates) != 1:
                raise ValueError(f"Specify structure_field; detected {len(candidates)} candidates: {[c.model_dump() for c in candidates]}")
            primary = candidates[0]
        for mapping in (primary, request.fallback_field):
            if mapping is not None and mapping.name not in fields:
                raise ValueError(f"Structure field not found: {mapping.name}")
        if request.fallback_field and request.fallback_field.name == primary.name:
            raise ValueError("Primary and fallback fields must differ")
        dataset_id = "ds_" + uuid.uuid4().hex
        ds = Dataset(metadata=Metadata(dataset_id=dataset_id, source_path=str(path), structure_field=primary, fallback_field=request.fallback_field, preprocessing=request.preprocessing.model_copy(deep=True), versions=software_versions()))
        parse_cache: dict[tuple[str, str], tuple[Optional[int], Optional[str]]] = {}
        for i, (attributes, line) in enumerate(raw_rows):
            if i % 128 == 0:
                control.step(i, len(raw_rows), "Parse structures")
            mapping = primary
            value = attributes.get(mapping.name)
            if is_blank(value) and request.fallback_field is not None:
                mapping = request.fallback_field
                value = attributes.get(mapping.name)
            row = Row(attributes, i + 1, line, mapping.name, value, "valid")
            if is_blank(value):
                row.status, row.error = "missing", "Missing structure"
            elif not isinstance(value, str):
                row.status, row.error = "invalid", "Structure value must be a string"
            else:
                cache_key = (mapping.format, value.strip())
                if cache_key not in parse_cache:
                    try:
                        mol = parse_molecule(value, mapping.format, request.preprocessing)
                        key = structure_key(mol)
                        mi = ds.exact.get(key)
                        if mi is None:
                            mi = len(ds.molecules)
                            ds.exact[key] = mi
                            ds.molecules.append(mol)
                            ds.keys.append(key)
                            ds.fragment_counts.append(len(Chem.GetMolFrags(mol)))
                            ds.achiral_exact.setdefault(structure_key(mol, True), set()).add(mi)
                            ds.library.AddMol(mol)
                        parse_cache[cache_key] = (mi, None)
                    except (ValueError, RuntimeError) as exc:
                        parse_cache[cache_key] = (None, str(exc))
                row.mol_index, row.error = parse_cache[cache_key]
                if row.mol_index is None:
                    row.status = "invalid"
            ds.rows.append(row)
        self._fingerprints(ds, False, control)
        control.step(len(ds.rows), len(ds.rows), "Dataset ready")
        quality = self._quality(ds, list(range(len(ds.rows))))
        preview = list(islice((self._record(ds, i) for i, row in enumerate(ds.rows) if row.status != "valid"), 20))
        control.check()
        self.datasets[dataset_id] = ds
        return LoadResult(metadata=ds.metadata, quality=quality, issue_preview=preview)

    def _dataset(self, dataset_id: str) -> Dataset:
        if dataset_id not in self.datasets:
            raise ValueError(f"Unknown or released dataset_id: {dataset_id}")
        return self.datasets[dataset_id]

    def _fingerprints(self, ds: Dataset, chirality: bool, control: Control) -> list:
        if chirality not in ds.fingerprints:
            gen = fingerprint_generator(chirality)
            fps = []
            for i, mol in enumerate(ds.molecules):
                if i % 128 == 0:
                    control.step(i, len(ds.molecules), "Compute Morgan fingerprints")
                fps.append(gen.GetFingerprint(mol))
            control.check()
            ds.fingerprints[chirality] = fps
        return ds.fingerprints[chirality]

    def _compile(self, expression: Expression, ds: Dataset):
        leaves: dict[str, Condition] = {}
        queries = {}
        resolved = {}
        node_count = 0

        def visit(node, depth):
            nonlocal node_count
            node_count += 1
            if depth > 16 or node_count > 64:
                raise ValueError("Expression is limited to 64 nodes and 16 levels")
            if isinstance(node, Group):
                for arg in node.args:
                    visit(arg, depth + 1)
            else:
                if node.id in leaves:
                    raise ValueError(f"Duplicate condition ID: {node.id}")
                leaves[node.id] = node
                if node.format in ("smarts", "motif"):
                    query, smarts = parse_pattern(node.format, node.value)
                    resolved[node.id] = smarts
                else:
                    query = parse_molecule(node.value, node.format, ds.metadata.preprocessing)
                    if node.type == "substructure":
                        resolved[node.id] = Chem.MolToSmarts(query)
                queries[node.id] = query

        visit(expression, 0)
        return leaves, queries, resolved

    def _leaf_matches(self, ds: Dataset, leaf: Condition, query, control: Control):
        hits: set[int] = set()
        scores = None
        if leaf.type == "exact":
            key = structure_key(query, leaf.ignore_stereochemistry)
            if leaf.ignore_stereochemistry:
                hits = ds.achiral_exact.get(key, set()).copy()
            elif key in ds.exact:
                hits.add(ds.exact[key])
        elif leaf.type == "substructure":
            for start in range(0, len(ds.molecules), 512):
                control.step(start, len(ds.molecules), f"Substructure {leaf.id}")
                end = min(start + 512, len(ds.molecules))
                # Set maxResults explicitly: RDKit's default silently caps large result sets.
                hits.update(ds.library.GetMatches(query, startIdx=start, endIdx=end, useChirality=leaf.use_chirality, numThreads=1, maxResults=end - start))
        elif leaf.type == "superstructure":
            for i, mol in enumerate(ds.molecules):
                if i % 128 == 0:
                    control.step(i, len(ds.molecules), f"Superstructure {leaf.id}")
                if query.HasSubstructMatch(mol, useChirality=leaf.use_chirality):
                    hits.add(i)
        else:
            query_fp = fingerprint_generator(leaf.include_chirality).GetFingerprint(query)
            fps = self._fingerprints(ds, leaf.include_chirality, control)
            scores = []
            for start in range(0, len(fps), 512):
                control.step(start, len(fps), f"Tanimoto {leaf.id}")
                batch = DataStructs.BulkTanimotoSimilarity(query_fp, fps[start:start + 512])
                hits.update(start + j for j, score in enumerate(batch) if score >= leaf.threshold)
                scores.extend(batch)
        control.check()
        return hits, scores

    def _evaluate(self, ds, expression, leaves, queries, masks, control):
        universe = set(range(len(ds.molecules)))
        evidence = {}

        def fragment_eval(node, fragment):
            if isinstance(node, Condition):
                return fragment.HasSubstructMatch(queries[node.id], useChirality=node.use_chirality)
            values = (fragment_eval(arg, fragment) for arg in node.args)
            return all(values) if node.op == "and" else any(values)

        def evaluate(node, path="root"):
            control.check()
            if isinstance(node, Condition):
                return masks[node.id]
            values = [evaluate(arg, f"{path}.{i}") for i, arg in enumerate(node.args)]
            if node.op == "not":
                return universe - values[0]
            candidates = set.intersection(*values) if node.op == "and" else set.union(*values)
            if node.scope == "same_fragment":
                witnesses = {}
                for count, mi in enumerate(sorted(candidates)):
                    if count % 128 == 0:
                        control.step(count, len(candidates), "Verify same-fragment scope")
                    if mi not in ds.fragments:
                        ds.fragments[mi] = Chem.GetMolFrags(ds.molecules[mi], asMols=True)
                    matches = [i for i, fragment in enumerate(ds.fragments[mi]) if fragment_eval(node, fragment)]
                    if matches:
                        witnesses[mi] = matches
                evidence[path] = witnesses
                return set(witnesses)
            return candidates

        return evaluate(expression), evidence

    @synchronized
    def search_molecules(self, request: SearchRequest, control: Optional[Control] = None) -> SearchResult:
        control = control or Control()
        control.check()
        ds = self._dataset(request.dataset_id)
        leaves, queries, resolved = self._compile(request.expression, ds)
        similarity_ids = [k for k, leaf in leaves.items() if leaf.type == "similarity"]
        sort_by = request.sort_by
        if sort_by is None:
            if len(similarity_ids) > 1:
                raise ValueError("Multiple similarity conditions require sort_by=<condition ID> or row_order")
            sort_by = similarity_ids[0] if similarity_ids else "row_order"
        if sort_by != "row_order" and sort_by not in similarity_ids:
            raise ValueError("sort_by must be a similarity condition ID or row_order")
        cache_key = json.dumps([request.expression.model_dump(mode="json"), sort_by], sort_keys=True, ensure_ascii=False)
        if cache_key in ds.search_keys:
            state = self.results[ds.search_keys[cache_key]]
        else:
            masks, scores = {}, {}
            for key, leaf in leaves.items():
                masks[key], leaf_scores = self._leaf_matches(ds, leaf, queries[key], control)
                if leaf_scores is not None:
                    scores[key] = leaf_scores
            matched, evidence = self._evaluate(ds, request.expression, leaves, queries, masks, control)
            indices = []
            for i, row in enumerate(ds.rows):
                if i % 512 == 0:
                    control.step(i, len(ds.rows), "Assemble hits")
                if row.mol_index in matched:
                    indices.append(i)
            if sort_by != "row_order":
                indices.sort(key=lambda i: (-scores[sort_by][ds.rows[i].mol_index], i))
            state = SearchState("res_" + uuid.uuid4().hex, request.dataset_id, request.expression.model_copy(deep=True), sort_by, indices, masks, scores, evidence, resolved)
            control.check()
            self.results[state.result_id] = state
            ds.search_keys[cache_key] = state.result_id
        control.step(len(state.row_indices), len(state.row_indices), "Search complete")
        return SearchResult(metadata=ds.metadata, result_id=state.result_id, expression=state.expression, sort_by=state.sort_by, fingerprint={"algorithm": "Morgan", "radius": 2, "fpSize": 1024, "countSimulation": False, "metric": "Tanimoto", "includeChirality": {k: leaves[k].include_chirality for k in similarity_ids}}, resolved_patterns=state.resolved_patterns, total_hits=len(state.row_indices), limit=request.limit, offset=request.offset, records=[self._record(ds, i, state) for i in state.row_indices[request.offset:request.offset + request.limit]])

    def _select(self, request: Selection):
        if request.result_id is not None:
            if request.result_id not in self.results:
                raise ValueError(f"Unknown or released result_id: {request.result_id}")
            state = self.results[request.result_id]
            return self._dataset(state.dataset_id), state.row_indices, state
        ds = self._dataset(request.dataset_id)
        return ds, list(range(len(ds.rows))), None

    def _quality(self, ds: Dataset, indices: list[int]) -> Quality:
        counts = Counter(ds.rows[i].mol_index for i in indices if ds.rows[i].status == "valid")
        missing = sum(ds.rows[i].status == "missing" for i in indices)
        invalid = sum(ds.rows[i].status == "invalid" for i in indices)
        valid = sum(counts.values())
        return Quality(total_records=len(indices), valid_records=valid, missing_structures=missing, invalid_structures=invalid, valid_fraction=valid / len(indices) if indices else 0, unique_structures=len(counts), duplicate_groups=sum(n > 1 for n in counts.values()), duplicate_records=sum(n - 1 for n in counts.values()), multi_fragment_records=sum(n for mi, n in counts.items() if ds.fragment_counts[mi] > 1))

    def _record(self, ds: Dataset, index: int, state: Optional[SearchState] = None, motif_masks=None, with_descriptors=False) -> RecordResult:
        row = ds.rows[index]
        mi = row.mol_index
        return RecordResult(record_id=f"row-{row.row_number:06d}", row_number=row.row_number, source_line=row.source_line, attributes=row.attributes, structure_field=row.structure_field, original_structure=row.original_structure, canonical_smiles=ds.keys[mi] if mi is not None else None, status=row.status, error=row.error, condition_matches={key: mi in hits for key, hits in state.conditions.items()} if state else {}, similarity_scores={key: values[mi] for key, values in state.scores.items()} if state and mi is not None else {}, matched_fragments={path: by_mol.get(mi, []) for path, by_mol in state.fragment_evidence.items()} if state else {}, descriptors=ds.descriptors.get(mi, {}) if with_descriptors else {}, motif_matches={key: mi in hits for key, hits in (motif_masks or {}).items()}, fragment_count=ds.fragment_counts[mi] if mi is not None else 0, analysis_error=ds.descriptor_errors.get(mi) if with_descriptors else None)

    def _analysis(self, ds, indices, patterns, control):
        selected_mols = {ds.rows[i].mol_index for i in indices if ds.rows[i].mol_index is not None}
        for n, mi in enumerate(sorted(selected_mols)):
            if n % 128 == 0:
                control.step(n, len(selected_mols), "Compute descriptors")
            if mi not in ds.descriptors and mi not in ds.descriptor_errors:
                try:
                    values = {name: fn(ds.molecules[mi]) for name, fn in DESCRIPTORS.items()}
                    if any(not math.isfinite(v) for v in values.values()):
                        raise ValueError("Non-finite descriptor")
                    ds.descriptors[mi] = values
                except (ValueError, RuntimeError, OverflowError) as exc:
                    ds.descriptor_errors[mi] = str(exc)
        patterns = patterns if patterns is not None else [PatternRequest(id=p.id, value=p.id) for p in PATTERNS]
        motif_masks = {}
        motif_summaries = []
        quality = self._quality(ds, indices)
        for pattern in patterns:
            if pattern.id in motif_masks:
                raise ValueError(f"Duplicate analysis pattern ID: {pattern.id}")
            query, smarts = parse_pattern(pattern.format, pattern.value)
            leaf = Condition(id=pattern.id, type="substructure", format="smarts", value=smarts)
            hits, _ = self._leaf_matches(ds, leaf, query, control)
            motif_masks[pattern.id] = hits
            count = sum(ds.rows[i].mol_index in hits for i in indices)
            motif_summaries.append(MotifSummary(pattern=pattern, smarts=smarts, matched_records=count, fraction_of_valid=count / quality.valid_records if quality.valid_records else 0))
        summaries = {}
        for name in DESCRIPTORS:
            values = [ds.descriptors[ds.rows[i].mol_index][name] for i in indices if ds.rows[i].mol_index in ds.descriptors]
            summaries[name] = NumericSummary(count=len(values), minimum=min(values) if values else None, maximum=max(values) if values else None, mean=statistics.fmean(values) if values else None, median=statistics.median(values) if values else None)
            control.check()
        groups = {}
        for i in indices:
            mi = ds.rows[i].mol_index
            if mi is not None:
                groups.setdefault(mi, []).append(f"row-{ds.rows[i].row_number:06d}")
        duplicates = [DuplicateGroup(canonical_smiles=ds.keys[mi], record_ids=ids[:20], count=len(ids), truncated=len(ids) > 20) for mi, ids in groups.items() if len(ids) > 1][:50]
        summary = AnalysisSummary(quality=quality, descriptors=summaries, motifs=motif_summaries, duplicate_group_preview=duplicates, descriptor_failures=sum(ds.rows[i].mol_index in ds.descriptor_errors for i in indices))
        control.step(len(indices), len(indices), "Analysis complete")
        return summary, motif_masks

    @synchronized
    def analyze_molecules(self, request: AnalysisRequest, control: Optional[Control] = None) -> AnalysisResult:
        control = control or Control()
        control.check()
        ds, indices, state = self._select(request)
        summary, masks = self._analysis(ds, indices, request.patterns, control)
        return AnalysisResult(metadata=ds.metadata, result_id=request.result_id, summary=summary, total_records=len(indices), offset=request.offset, limit=request.limit, records=[self._record(ds, i, state, masks, True) for i in indices[request.offset:request.offset + request.limit]])

    @synchronized
    def export_results(self, request: ExportRequest, control: Optional[Control] = None) -> ExportResult:
        control = control or Control()
        control.check()
        ds, indices, state = self._select(request)
        target = Path(request.output_path).expanduser().resolve()
        if target == Path(ds.metadata.source_path):
            raise ValueError("Export cannot overwrite the input dataset")
        if target.exists() and not request.overwrite:
            raise ValueError("Output exists; choose another path or set overwrite=true")
        if request.kind != "analysis" and request.patterns is not None:
            raise ValueError("Export patterns apply only to kind=analysis")
        summary, masks = self._analysis(ds, indices, request.patterns, control) if request.kind == "analysis" else (None, {})
        counts = Counter(ds.rows[i].mol_index for i in indices if ds.rows[i].mol_index is not None)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temp.open("x", encoding="utf-8-sig" if request.format == "csv" else "utf-8", newline="") as stream:
                writer = None
                if request.format == "json":
                    header = {"metadata": ds.metadata.model_dump(mode="json"), "result_id": request.result_id, "kind": request.kind, "quality": self._quality(ds, indices).model_dump(mode="json"), "summary": summary.model_dump(mode="json") if summary else None, "query": state.expression.model_dump(mode="json") if state else None}
                    serialized = json.dumps(header, ensure_ascii=False, allow_nan=False)
                    stream.write(serialized[:-1] + ', "records": [')
                else:
                    fields = list(dict.fromkeys(k for i in indices for k in ds.rows[i].attributes))
                    columns = ["record_id", "row_number", "source_line", "status", "error", "structure_field", "original_structure", "canonical_smiles", "fragment_count", "duplicate_group_size", "analysis_error", "matched_fragments"]
                    columns += [f"source.{key}" for key in fields]
                    columns += [f"condition.{key}" for key in state.conditions] if state else []
                    columns += [f"similarity.{key}" for key in state.scores] if state else []
                    columns += [f"descriptor.{key}" for key in DESCRIPTORS] if summary else []
                    columns += [f"motif.{key}" for key in masks]
                    writer = csv.DictWriter(stream, fieldnames=columns)
                    writer.writeheader()
                for n, i in enumerate(indices):
                    if n % 128 == 0:
                        control.step(n, len(indices), "Export records")
                    item = self._record(ds, i, state, masks, summary is not None).model_dump(mode="json")
                    item["duplicate_group_size"] = counts.get(ds.rows[i].mol_index, 0)
                    if request.format == "json":
                        if n:
                            stream.write(",")
                        json.dump(item, stream, ensure_ascii=False, allow_nan=False)
                    else:
                        flat = {key: value for key, value in item.items() if key not in ("attributes", "condition_matches", "similarity_scores", "descriptors", "motif_matches")}
                        for source, prefix in [("attributes", "source"), ("condition_matches", "condition"), ("similarity_scores", "similarity"), ("descriptors", "descriptor"), ("motif_matches", "motif")]:
                            for key, value in item[source].items():
                                flat[f"{prefix}.{key}"] = value
                        writer.writerow({key: json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, (dict, list)) else value for key, value in flat.items()})
                if request.format == "json":
                    stream.write("]}\n")
                stream.flush()
                os.fsync(stream.fileno())
            control.check()
            if request.overwrite:
                os.replace(temp, target)
            elif os.name == "nt":
                # Windows rename is atomic and fails if the destination exists.
                os.rename(temp, target)
            else:
                # Atomic no-clobber publication; temporary file is on the same filesystem.
                os.link(temp, target)
                temp.unlink()
        finally:
            temp.unlink(missing_ok=True)
        return ExportResult(metadata=ds.metadata, output_path=str(target), format=request.format, kind=request.kind, exported_records=len(indices), summary=summary)

    @synchronized
    def release_dataset(self, dataset_id: str, control: Optional[Control] = None) -> ReleaseResult:
        (control or Control()).check()
        self._dataset(dataset_id)
        ids = [key for key, state in self.results.items() if state.dataset_id == dataset_id]
        for key in ids:
            del self.results[key]
        del self.datasets[dataset_id]
        return ReleaseResult(dataset_id=dataset_id, released_results=len(ids))
