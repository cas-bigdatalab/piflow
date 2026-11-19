"""输入源适配器基类与确定性匹配辅助。

适配器只负责“列出可用数据源 / 列目录 / 校验路径”，
具体选择哪一类节点由 registry 决定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from services.source_resolver.schema import ResolvedSource, SourceCandidate

_FILE_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_\-./\\]+\.[A-Za-z0-9]{1,8}")


class SourceAdapterError(RuntimeError):
    """适配器访问数据源失败（网络、鉴权、配置缺失等）。"""


@dataclass(frozen=True)
class SourceEntry:
    """一个可选择的数据源实例或数据源根。"""

    type_code: str
    source_id: str
    display_name: str
    root: str = ""
    path: str = ""


@dataclass(frozen=True)
class PathMatch:
    """路径匹配结果：已确认路径、待确认候选，或两者都没有。"""

    paths: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()


def normalize_text(value: Any) -> str:
    return str(value or "").strip().lower()


def extract_file_tokens(message: str) -> list[str]:
    """提取消息中形如 `dir/order.csv` 的文件线索。"""
    tokens: list[str] = []
    for match in _FILE_TOKEN_PATTERN.finditer(str(message or "")):
        token = match.group(0).strip().strip("`\"'").replace("\\", "/")
        token = token.lstrip("./")
        if token and token not in tokens:
            tokens.append(token)
    return tokens


class BaseSourceAdapter:
    """确定性匹配模板：先选数据源实例，再定位文件路径。"""

    type_code: str = ""
    skill_name: str = ""
    path_param: str = ""
    source_param: str | None = None
    path_label: str = "文件路径"
    max_scan_dirs: int = 20
    max_scan_depth: int = 3

    def list_sources(self) -> list[SourceEntry]:
        raise NotImplementedError

    def list_children(self, entry: SourceEntry, relative_path: str = "") -> list[dict[str, Any]]:
        return []

    def output_for_path(self, path: str) -> str:
        return PurePosixPath(path).name

    def build_params(self, entry: SourceEntry, path: str) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if self.source_param:
            params[self.source_param] = entry.source_id
        params[self.path_param] = path
        params["output"] = self.output_for_path(path)
        return params

    def resolve(self, message: str) -> list[ResolvedSource]:
        entries = self.list_sources()
        if not entries:
            return [self._unresolved("未找到已登记的数据源实例")]

        matched = self._match_entries(message, entries)
        if len(matched) > 1:
            return [self._ambiguous_entries(matched, "匹配到多个数据源实例，需要用户确认")]
        if len(matched) == 1:
            entry = matched[0]
        elif len(entries) == 1:
            entry = entries[0]
        else:
            return [self._ambiguous_entries(entries, "未指定具体数据源实例，需要用户确认")]

        return self._resolve_entry(message, entry)

    # ------------------------------------------------------------------ hooks

    def _default_path(self, entry: SourceEntry) -> str | None:
        """没有文件名线索时的兜底路径；默认要求用户补充。"""
        return None

    def _candidate_paths(self, entry: SourceEntry) -> list[str]:
        """路径无法定位时返回候选文件；默认不提供候选。"""
        return []

    # --------------------------------------------------------------- matching

    def _match_entries(self, message: str, entries: list[SourceEntry]) -> list[SourceEntry]:
        text = normalize_text(message)
        matched: list[SourceEntry] = []
        for entry in entries:
            keys = (
                normalize_text(entry.source_id),
                normalize_text(entry.display_name),
                normalize_text(entry.root),
            )
            if any(key and key in text for key in keys) and entry not in matched:
                matched.append(entry)
        return matched

    def _resolve_entry(self, message: str, entry: SourceEntry) -> list[ResolvedSource]:
        matched = self._match_paths(message, entry)
        paths = list(matched.paths)

        if not paths and not matched.candidates:
            fallback = self._default_path(entry)
            if fallback:
                paths = [fallback]
            else:
                candidates = self._candidate_paths(entry)
                if not candidates:
                    return [
                        ResolvedSource(
                            type_code=self.type_code,
                            display_name=entry.display_name,
                            skill_name=self.skill_name,
                            source_id=entry.source_id,
                            validated=False,
                            reason=f"已确定数据源，但缺少可定位的{self.path_label}，需要用户补充",
                        )
                    ]
                matched = PathMatch(candidates=tuple(candidates))

        if not paths:
            candidates = [
                SourceCandidate(
                    type_code=self.type_code,
                    display_name=f"{entry.display_name} / {path}",
                    skill_name=self.skill_name,
                    source_id=entry.source_id,
                    path=path,
                )
                for path in matched.candidates
            ]
            return [
                ResolvedSource(
                    type_code=self.type_code,
                    display_name=entry.display_name,
                    skill_name=self.skill_name,
                    source_id=entry.source_id,
                    validated=False,
                    reason="匹配到多个文件，需要用户确认",
                    candidates=candidates,
                )
            ]

        return [
            ResolvedSource(
                type_code=self.type_code,
                display_name=f"{entry.display_name} / {path}",
                skill_name=self.skill_name,
                params=self.build_params(entry, path),
                source_id=entry.source_id,
                validated=True,
            )
            for path in paths
        ]

    def _match_paths(self, message: str, entry: SourceEntry) -> PathMatch:
        tokens = extract_file_tokens(message)
        if not tokens:
            return PathMatch()

        # 消息中所有能精确校验的路径都作为独立输入，后续一个路径对应一个节点。
        exact = [token for token in tokens if self._is_file(entry, token)]
        if exact:
            return PathMatch(paths=tuple(dict.fromkeys(exact)))

        wanted = {PurePosixPath(token).name.lower() for token in tokens}
        matches = self._find_files_by_name(entry, wanted)
        if len(matches) == 1:
            return PathMatch(paths=(matches[0],))
        if len(matches) > 1:
            return PathMatch(candidates=tuple(matches))
        return PathMatch()

    def _is_file(self, entry: SourceEntry, relative_path: str) -> bool:
        path = relative_path.strip("/")
        if not path:
            return False
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        try:
            children = self.list_children(entry, parent)
        except SourceAdapterError:
            return False
        return any(
            child.get("type") == "file" and child.get("path") == path
            for child in children
        )

    def _find_files_by_name(self, entry: SourceEntry, wanted_names: set[str]) -> list[str]:
        if not wanted_names:
            return []

        matches: list[str] = []
        visited_dirs: list[str] = [""]
        scanned = 0
        depth = 0
        while visited_dirs and depth <= self.max_scan_depth and scanned < self.max_scan_dirs:
            next_dirs: list[str] = []
            for relative_dir in visited_dirs:
                if scanned >= self.max_scan_dirs:
                    break
                scanned += 1
                try:
                    children = self.list_children(entry, relative_dir)
                except SourceAdapterError:
                    continue
                for child in children:
                    child_type = child.get("type")
                    child_path = str(child.get("path") or "").strip("/")
                    if not child_path:
                        continue
                    if child_type == "file":
                        if PurePosixPath(child_path).name.lower() in wanted_names and child_path not in matches:
                            matches.append(child_path)
                    elif child_type == "directory":
                        next_dirs.append(child_path)
            visited_dirs = next_dirs
            depth += 1
        return matches

    # ---------------------------------------------------------------- helpers

    def _unresolved(self, reason: str) -> ResolvedSource:
        return ResolvedSource(
            type_code=self.type_code,
            display_name="",
            skill_name=self.skill_name,
            validated=False,
            reason=reason,
        )

    def _ambiguous_entries(self, entries: list[SourceEntry], reason: str) -> ResolvedSource:
        candidates = [
            SourceCandidate(
                type_code=self.type_code,
                display_name=entry.display_name,
                skill_name=self.skill_name,
                source_id=entry.source_id,
                path=entry.path,
                reason=reason,
            )
            for entry in entries
        ]
        return ResolvedSource(
            type_code=self.type_code,
            display_name="",
            skill_name=self.skill_name,
            validated=False,
            reason=reason,
            candidates=candidates,
        )
