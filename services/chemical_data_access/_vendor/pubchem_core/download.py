"""Plan CID searches, recheck PubChem numeric values and publish CSV + provenance."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import platform
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .client import APIError, Client, IncompleteResult, PUG, EUTILS


def batches(values, size=200):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def exclusion_cids(query, client, exclude, info):
    """Collect the union of PubChem CIDs matched by the exclusion structures (NOT semantics)."""
    if not exclude:
        return set()
    cids = set()
    for structure in exclude:
        cids.update(client.structure_search(structure, query.candidate_limit + 1))
    info["exclude_searches"] = [{"mode": s.mode, "format": s.format} for s in exclude]
    info["excluded_cid_count"] = len(cids)
    return cids


def candidate_source(query, client, exclude=None):
    history = client.property_search(query.entrez_term()) if query.filters else None
    info = {"property_index_count": history["count"] if history else None, "entrez_term": query.entrez_term() or None, "structure_searches": [], "restriction": "none"}
    if history is not None and history["count"] == 0:
        return iter(()), 0, True, info
    excluded = exclusion_cids(query, client, exclude, info)
    if not query.structures:
        if history["count"] > query.candidate_limit and (query.max_records is None or query.max_records > query.candidate_limit) and not query.allow_partial:
            raise IncompleteResult("Property search exceeds candidate_limit and cannot satisfy the requested extraction; narrow the ranges, increase the budget or explicitly allow partial results")
        info["restriction"] = "Entrez numeric ranges"
        pages = client.property_ids(history, query.candidate_limit)
        ids = [cid for page in pages for cid in page]
        if excluded:
            # 排除集只能通过逐条比对差集，必须先把候选 CID 物化。
            before = len(ids)
            ids = [cid for cid in ids if cid not in excluded]
            info["excluded_by_structure"] = before - len(ids)
        return iter(batches(ids)), len(ids), history["count"] <= query.candidate_limit, info

    seed = None
    cachekey = None
    if history is not None and history["count"] <= query.candidate_limit:
        seed = [cid for page in client.property_ids(history, query.candidate_limit) for cid in page]
        if len(seed) != history["count"]:
            raise APIError("Incomplete property seed; refusing an unrestricted structure search")
        cachekey = client.upload_cache(seed)
        info["restriction"] = "Entrez numeric ranges -> PubChem cachekey"
    elif history is not None:
        info["restriction"] = "Structure candidates followed by PubChem property-value filtering; property index is too large to cache"

    lists, complete = [], True
    for index, structure in enumerate(query.structures):
        ids = client.structure_search(structure, query.candidate_limit + 1, cachekey)
        if seed is not None and not set(ids).issubset(set(seed)):
            raise APIError("PubChem structure search returned CIDs outside its property restriction")
        capped = len(ids) > query.candidate_limit
        complete &= not capped
        lists.append(ids[:query.candidate_limit])
        info["structure_searches"].append({"index": index, "mode": structure.mode, "format": structure.format, "returned_count": len(ids), "candidate_cap_reached": capped})
    if query.combine == "and":
        allowed = set(lists[0]).intersection(*(set(ids) for ids in lists[1:]))
        combined = [cid for cid in lists[0] if cid in allowed]
    else:
        combined = list(dict.fromkeys(cid for ids in lists for cid in ids))
    if excluded:
        before = len(combined)
        combined = [cid for cid in combined if cid not in excluded]
        info["excluded_by_structure"] = before - len(combined)
    if len(combined) > query.candidate_limit:
        combined = combined[:query.candidate_limit]
        complete = False
        info["combined_candidate_cap_reached"] = True
    return iter(batches(combined)), len(combined), complete, info


def publish_new(source, target, overwrite):
    if overwrite:
        os.replace(source, target)
    elif os.name == "nt":
        os.rename(source, target)
    else:
        os.link(source, target)
        source.unlink()


def publish_pair(pairs, overwrite):
    """Rollback already-published files if the second publication fails."""
    backups, published = {}, []
    try:
        if overwrite:
            for _, target in pairs:
                if target.exists():
                    backup = target.with_name(f".{target.name}.{uuid.uuid4().hex}.backup")
                    shutil.copy2(target, backup)
                    backups[target] = backup
        for source, target in pairs:
            publish_new(source, target, overwrite)
            published.append(target)
    except BaseException:
        for target in reversed(published):
            if target in backups:
                os.replace(backups.pop(target), target)
            else:
                target.unlink(missing_ok=True)
        raise
    finally:
        for backup in backups.values():
            backup.unlink(missing_ok=True)


def download(query, output, client=None, overwrite=False, exclude=None):
    """Download matching compounds; ``exclude`` structures are subtracted as a union (NOT)."""
    client = client or Client()
    output = Path(output).expanduser().resolve()
    manifest_path = output.with_name(output.name + ".metadata.json")
    if output.suffix.casefold() != ".csv":
        raise ValueError("Output must have a .csv extension")
    for target in (output, manifest_path):
        if target.exists() and not overwrite:
            raise ValueError(f"Output exists: {target}; choose another path or use --overwrite")
    output.parent.mkdir(parents=True, exist_ok=True)
    lock = output.with_name("." + output.name + ".lock")
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise ValueError(f"Another download owns {lock}; resolve the existing operation before retrying") from exc
    os.close(fd)
    csv_temp = output.with_name(f".{output.name}.{uuid.uuid4().hex}.tmp")
    meta_temp = manifest_path.with_name(f".{manifest_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        pages, available, search_complete, search_info = candidate_source(query, client, exclude)
        columns = query.columns()
        properties = [name for name in columns if name not in ("CID", "PubChemURL")]
        written = evaluated = fetched = excluded = missing_filter_values = 0
        preview = []
        stop_reason = "exhausted"
        started_at = datetime.now(timezone.utc).isoformat()
        with csv_temp.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            stop = False
            for cids in pages:
                rows = client.properties(cids, properties)
                fetched += len(rows)
                for row in rows:
                    evaluated += 1
                    if any(row.get(name) is None for name in query.filters):
                        missing_filter_values += 1
                    if any(not bounds.matches(row.get(name)) for name, bounds in query.filters.items()):
                        excluded += 1
                        continue
                    if not isinstance(row.get("SMILES"), str) or not row["SMILES"]:
                        raise APIError(f"PubChem CID {row['CID']} has no SMILES in the property response")
                    record = {name: row.get(name) for name in columns}
                    record["PubChemURL"] = f"https://pubchem.ncbi.nlm.nih.gov/compound/{row['CID']}"
                    writer.writerow({name: json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, (list, dict)) else value for name, value in record.items()})
                    written += 1
                    if len(preview) < 5:
                        preview.append(record)
                    if query.max_records is not None and written >= query.max_records:
                        stop = True
                        stop_reason = "record_limit" if evaluated < available else "exhausted"
                        break
                if client.progress:
                    client.progress(f"Evaluated {evaluated} candidates; exported {written} rows")
                if stop:
                    break
            stream.flush()
            os.fsync(stream.fileno())

        target_met = query.max_records is not None and written >= query.max_records
        if not search_complete and not target_met and not query.allow_partial:
            raise IncompleteResult("Candidate limit reached before the requested extraction was satisfied; narrow the query, increase candidate_limit or explicitly set allow_partial=true")
        extraction_complete = search_complete and evaluated == available
        reasons = []
        if not search_complete:
            reasons.append("candidate_limit")
        if evaluated < available:
            reasons.append("record_limit")
        if not extraction_complete and stop_reason == "exhausted":
            stop_reason = "candidate_limit"
        digest = hashlib.sha256()
        with csv_temp.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        from rdkit import rdBase
        import pydantic
        manifest = {
            "ok": True,
            "source": "PubChem Compound",
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
            "property_download_started_at_utc": started_at,
            "query": query.model_dump(mode="json"),
            "exclude_structures": [structure.model_dump(mode="json") for structure in (exclude or [])],
            **query.limit_metadata(),
            "output_path": str(output),
            "metadata_path": str(manifest_path),
            "columns": columns,
            "exported_records": written,
            "candidate_set_size": available,
            "candidates_fetched": fetched,
            "candidates_evaluated": evaluated,
            "excluded_by_property_recheck": excluded,
            "records_missing_filter_values": missing_filter_values,
            "candidate_search_complete": search_complete,
            "extraction_complete": extraction_complete,
            "total_matching_records": written if extraction_complete else None,
            "stop_reason": stop_reason,
            "limit_reasons": reasons,
            "partial_results_explicitly_allowed": query.allow_partial,
            "selection_order": "PubChem/Entrez service order; CID combinations preserve first occurrence; not a similarity ranking",
            "search": search_info,
            "api_requests": client.requests,
            "api_sources": [PUG, EUTILS] if query.filters else [PUG],
            "similarity_algorithm": "PubChem 2D fingerprint / Tanimoto, integer threshold 0..100; no per-hit scores returned" if any(s.mode == "similarity" for s in query.structures) else None,
            "versions": {"pubchem-download-skill": __version__, "python": platform.python_version(), "rdkit": rdBase.rdkitVersion, "pydantic": pydantic.__version__},
            "csv_sha256": digest.hexdigest(),
        }
        with meta_temp.open("x", encoding="utf-8") as stream:
            json.dump(manifest, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        publish_pair([(csv_temp, output), (meta_temp, manifest_path)], overwrite)
        return {**manifest, "preview": preview}
    finally:
        csv_temp.unlink(missing_ok=True)
        meta_temp.unlink(missing_ok=True)
        lock.unlink(missing_ok=True)
