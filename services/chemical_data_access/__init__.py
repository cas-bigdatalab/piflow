"""化工数据接入能力：本地结构筛选、PubChem 条件下载、文件入库。"""

from __future__ import annotations

from .molecule import search_molecules
from .pubchem import download_compounds
from .registry import register_file_as_dataset

__all__ = [
    "download_compounds",
    "register_file_as_dataset",
    "search_molecules",
]
