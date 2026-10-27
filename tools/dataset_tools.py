"""数据集检索与预览工具（本地文件系统版）。

面向 Dataset Assistant subagent，直接作为 langchain tool 挂载，
不注册进全局 registry，避免影响主 agent 工具列表。

返回值 schema 预留 source 字段（当前固定为 local），
后续接入 MCP 远程数据集时无需改动接口。
"""
from __future__ import annotations

import csv
import io
import json
import tarfile
import zipfile
from datetime import datetime
from pathlib import Path

from langchain.tools import tool

from infra.config_loader import resolve_workspace_root

WORKSPACE_ROOT = resolve_workspace_root()
DATASET_ROOT = (WORKSPACE_ROOT / "dataset").resolve()

# 支持预览的文本扩展名
_TEXT_EXTS = {".md", ".txt", ".json", ".jsonl", ".log", ".tsv"}
# 支持预览的压缩包扩展名
_ARCHIVE_EXTS = {".tar", ".gz", ".tgz", ".zip"}
# 单个单元格/单行内容截断长度
_CELL_LIMIT = 100
_LINE_LIMIT = 200
# 压缩包文件树最大条目数
_ARCHIVE_ENTRIES_LIMIT = 200
# 搜索结果最大条数
_SEARCH_RESULT_LIMIT = 50


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)}B" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}GB"


def _resolve_dataset_file(dataset_path: str) -> Path | None:
    """将数据集相对路径解析为绝对路径，并校验必须位于 dataset 目录内。"""
    if not dataset_path or not isinstance(dataset_path, str):
        return None
    candidate = (DATASET_ROOT / dataset_path.lstrip("/\\")).resolve()
    try:
        candidate.relative_to(DATASET_ROOT)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _iter_dataset_files() -> list[Path]:
    if not DATASET_ROOT.is_dir():
        return []
    files = [
        p for p in DATASET_ROOT.rglob("*")
        if p.is_file() and not p.name.startswith(".")
    ]
    return sorted(files, key=lambda p: p.name.lower())


def list_dataset_filenames() -> list[str]:
    """列出数据集目录下的全部文件名（含子目录），供意图预判使用。"""
    return [p.name for p in _iter_dataset_files()]


def _format_entry(path: Path, summary: str = "") -> str:
    stat = path.stat()
    rel = path.relative_to(DATASET_ROOT).as_posix()
    mtime = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"- 数据集名称: {path.name}",
        f"  source: local",
        f"  dataset_path: {rel}",
        f"  格式: {path.suffix.lstrip('.').lower() or 'unknown'}",
        f"  大小: {_human_size(stat.st_size)}",
        f"  修改时间: {mtime}",
    ]
    if summary:
        lines.append(f"  内容摘要: {summary}")
    return "\n".join(lines)


def _read_text_head(path: Path, max_chars: int = 300) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    text = " ".join(text.split())
    return text[:max_chars]


@tool
def dataset_search(keyword: str = "") -> str:
    """搜索本地数据集目录（workspace/dataset）下的数据集文件。

    按文件名对 keyword 做不区分大小写的模糊匹配；keyword 为空时列出全部数据集。
    同时会匹配数据集说明文档（*.md）的内容，并附带命中数据集的内容摘要。
    返回每个数据集的名称、source、dataset_path、格式、大小、修改时间。
    """
    files = _iter_dataset_files()
    if not files:
        return f"数据集目录不存在或为空: {DATASET_ROOT}"

    keyword_norm = (keyword or "").strip().lower()

    # 说明文档（md）内容用于关键词辅助匹配
    doc_files = [p for p in files if p.suffix.lower() == ".md"]
    doc_hits: dict[str, str] = {}
    if keyword_norm:
        for doc in doc_files:
            content = _read_text_head(doc, max_chars=2000)
            if keyword_norm in content.lower() or keyword_norm in doc.name.lower():
                doc_hits[doc.name] = content[:300]

    matched: list[tuple[Path, str]] = []
    for path in files:
        name_hit = not keyword_norm or keyword_norm in path.name.lower()
        # 命中说明文档关键词时，把该说明文档也作为结果呈现
        if name_hit or (path.name in doc_hits):
            summary = ""
            if path.suffix.lower() == ".md":
                summary = _read_text_head(path)
            matched.append((path, summary))

    matched = matched[:_SEARCH_RESULT_LIMIT]

    if not matched:
        return (
            f"未找到与「{keyword}」匹配的数据集。\n"
            f"数据集目录: {DATASET_ROOT}\n"
            "可尝试更换关键词，或将 keyword 置空列出全部数据集。"
        )

    header = f"共找到 {len(matched)} 个数据集（目录: workspace/dataset）:"
    body = "\n\n".join(_format_entry(p, s) for p, s in matched)
    return f"{header}\n\n{body}"


def _preview_tabular_row(row: list) -> str:
    cells = []
    for cell in row:
        text = "" if cell is None else str(cell)
        if len(text) > _CELL_LIMIT:
            text = text[:_CELL_LIMIT] + "..."
        cells.append(text)
    return " | ".join(cells)


def _preview_xlsx(path: Path, max_rows: int) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError:
        return "预览失败: 当前环境缺少 openpyxl，无法读取 xlsx 文件。"

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        lines: list[str] = []
        for sheet in wb.worksheets:
            lines.append(f"## 工作表: {sheet.title} (约 {sheet.max_row} 行 x {sheet.max_column} 列)")
            rows = sheet.iter_rows(values_only=True, max_row=max_rows + 1)
            for index, row in enumerate(rows):
                prefix = "(表头)" if index == 0 else f"(第{index}行)"
                lines.append(f"{prefix} {_preview_tabular_row(list(row))}")
            if sheet.max_row and sheet.max_row > max_rows + 1:
                lines.append(f"... 其余 {sheet.max_row - max_rows - 1} 行省略")
            lines.append("")
        return "\n".join(lines).strip()
    finally:
        wb.close()


def _preview_csv(path: Path, max_rows: int) -> str:
    raw = path.read_bytes()[:8192]
    text_head = raw.decode("utf-8", errors="ignore")
    try:
        dialect = csv.Sniffer().sniff(text_head)
    except csv.Error:
        dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel

    lines: list[str] = []
    total = 0
    with path.open("r", encoding="utf-8", errors="ignore", newline="") as fp:
        reader = csv.reader(fp, dialect)
        for row in reader:
            if total < max_rows + 1:
                prefix = "(表头)" if total == 0 else f"(第{total}行)"
                lines.append(f"{prefix} {_preview_tabular_row(row)}")
            total += 1
            if total > 2_000_000:  # 行数统计兜底，避免超大文件长时间计数
                break

    suffix = "+" if total > 2_000_000 else ""
    header = f"总行数: 约 {total}{suffix} 行（含表头）"
    return f"{header}\n" + "\n".join(lines)


def _preview_archive(path: Path) -> str:
    entries: list[tuple[str, int]] = []
    total_count = 0
    total_size = 0

    suffix = path.suffix.lower()
    name_lower = path.name.lower()

    if suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                total_count += 1
                total_size += info.file_size
                if len(entries) < _ARCHIVE_ENTRIES_LIMIT:
                    entries.append((info.filename, info.file_size))
    elif suffix in {".tar", ".gz", ".tgz"} or name_lower.endswith(".tar.gz"):
        mode = "r:gz" if (suffix in {".gz", ".tgz"} or name_lower.endswith(".tar.gz")) else "r:"
        with tarfile.open(path, mode) as tf:
            for member in tf:
                if not member.isfile():
                    continue
                total_count += 1
                total_size += member.size
                if len(entries) < _ARCHIVE_ENTRIES_LIMIT:
                    entries.append((member.name, member.size))
    else:
        return f"暂不支持预览该压缩格式: {path.suffix}"

    lines = [
        f"压缩包内共 {total_count} 个文件，解压后总大小约 {_human_size(total_size)}。",
        "文件树（前 {} 条）:".format(min(len(entries), _ARCHIVE_ENTRIES_LIMIT)),
    ]
    for name, size in entries:
        lines.append(f"- {name} ({_human_size(size)})")
    if total_count > len(entries):
        lines.append(f"... 其余 {total_count - len(entries)} 个文件省略")
    return "\n".join(lines)


def _preview_text(path: Path, max_rows: int) -> str:
    lines: list[str] = []
    with path.open("r", encoding="utf-8", errors="ignore") as fp:
        for index, line in enumerate(fp):
            if index >= max_rows:
                lines.append(f"... 后续内容省略（仅展示前 {max_rows} 行）")
                break
            text = line.rstrip("\n")
            if len(text) > _LINE_LIMIT:
                text = text[:_LINE_LIMIT] + "..."
            lines.append(text)
    return "\n".join(lines)


@tool
def dataset_preview(dataset_path: str, max_rows: int = 20) -> str:
    """预览本地数据集内容。

    dataset_path 为相对 workspace/dataset 的路径（如 CHEM-CORPUS-F068.xlsx），
    与 dataset_search 返回的 dataset_path 字段一致。

    - 表格类（xlsx/csv/tsv）: 返回行数、表头与前 max_rows 行样本；
    - 压缩包（tar/tar.gz/zip）: 返回内部文件树；
    - 文本类（md/txt/json 等）: 返回前 max_rows 行文本。
    """
    target = _resolve_dataset_file(dataset_path)
    if target is None:
        return (
            f"数据集不存在或路径非法: {dataset_path}\n"
            f"dataset_path 必须是 workspace/dataset 目录内的相对路径。"
        )

    max_rows = max(1, min(int(max_rows or 20), 100))
    suffix = target.suffix.lower()
    rel = target.relative_to(DATASET_ROOT).as_posix()
    header = (
        f"数据集: {target.name}\n"
        f"source: local\n"
        f"dataset_path: {rel}\n"
        f"格式: {suffix.lstrip('.') or 'unknown'}\n"
        f"大小: {_human_size(target.stat().st_size)}\n"
        "---"
    )

    try:
        if suffix in {".xlsx", ".xlsm", ".xls"}:
            body = _preview_xlsx(target, max_rows)
        elif suffix in {".csv", ".tsv"}:
            body = _preview_csv(target, max_rows)
        elif suffix in _ARCHIVE_EXTS or target.name.lower().endswith(".tar.gz"):
            body = _preview_archive(target)
        elif suffix in _TEXT_EXTS:
            body = _preview_text(target, max_rows)
        else:
            body = (
                f"暂不支持预览 {suffix or '未知'} 格式的内容，"
                "但可在 DAG 中通过 dataset_stop 正常引用该文件。"
            )
    except Exception as exc:
        body = f"预览失败: {type(exc).__name__}: {exc}"

    return f"{header}\n{body}"
