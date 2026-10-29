"""数据集管理模块：负责 dataset 表的初始化建表与从 CSV 初始化入库。

CSV 源文件默认位于 workspace/menu/ 目录下，文件名即"化学化工.csv"。
"""

from __future__ import annotations

import csv
import logging
import os
from contextlib import closing
from datetime import datetime
from typing import Optional

from psycopg2.extras import RealDictCursor

from database.postgres import get_connection

log = logging.getLogger(__name__)

# CSV 原始列名（保持与 CSV 文件表头完全一致）
CSV_COLUMNS: list[str] = [
    "_id",
    "_class",
    "corpusType",
    "cstr",
    "description",
    "field",
    "fileNumber",
    "geographicCoverage",
    "keywords",
    "language",
    "number",
    "publisher",
    "rawFormat",
    "size",
    "source",
    "status",
    "temporal",
    "title",
    "type",
    "updateAt",
    "usage",
    "version",
]

# CSV 列名 → DB 列名（全部 snake_case 小写，规避 PostgreSQL 未加引号标识符自动小写的坑）
CSV_TO_DB_COLUMN: dict[str, str] = {
    "_id": "_id",
    "_class": "_class",
    "corpusType": "corpus_type",
    "cstr": "cstr",
    "description": "description",
    "field": "field",
    "fileNumber": "file_number",
    "geographicCoverage": "geographic_coverage",
    "keywords": "keywords",
    "language": "language",
    "number": "number",
    "publisher": "publisher",
    "rawFormat": "raw_format",
    "size": "size",
    "source": "source",
    "status": "status",
    "temporal": "temporal",
    "title": "title",
    "type": "type",
    "updateAt": "update_at",
    "usage": "usage",
    "version": "version",
}

# 与 CSV_COLUMNS 顺序一一对应的 DB 列名列表，用于生成 INSERT / ON CONFLICT SQL
DB_COLUMNS: list[str] = [CSV_TO_DB_COLUMN[c] for c in CSV_COLUMNS]

# 项目根目录与数据集实体文件目录
PROJECT_ROOT: str = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATASET_FILE_REL_DIR: str = "workspace/dataset"
DATASET_FILE_ABS_DIR: str = os.path.join(PROJECT_ROOT, "workspace", "dataset")

# CSV 中各列的字段类型处理器：
#   空字符串 → None；数字 → int；updateAt → datetime；其余保持字符串
# 解析失败时返回 None，避免脏数据中断初始化。
def _to_int(value: str) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        log.warning("dataset csv: cannot parse int value=%r, fallback to NULL", value)
        return None


def _to_bigint(value: str) -> Optional[int]:
    return _to_int(value)  # PostgreSQL 中 BIGINT 即 Python int


def _parse_update_at(value: str) -> Optional[datetime]:
    if value is None or value == "":
        return None
    # 格式: 9/6/2026 04:07:22.488 (日/月/年 时:分:秒.毫秒)
    for fmt in ("%d/%m/%Y %H:%M:%S.%f", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    log.warning("dataset csv: cannot parse updateAt value=%r, fallback to NULL", value)
    return None


def _to_str(value: str) -> Optional[str]:
    if value is None:
        return None
    # 空字符串统一视为 NULL（避免数据库中出现无意义的空串）
    return value if value != "" else None


FIELD_CONVERTERS = {
    "_id": _to_str,
    "_class": _to_str,
    "corpusType": _to_str,
    "cstr": _to_str,
    "description": _to_str,
    "field": _to_str,
    "fileNumber": _to_int,
    "geographicCoverage": _to_str,
    "keywords": _to_str,
    "language": _to_str,
    "number": _to_bigint,
    "publisher": _to_str,
    "rawFormat": _to_str,
    "size": _to_bigint,
    "source": _to_str,
    "status": _to_int,
    "temporal": _to_str,
    "title": _to_str,
    "type": _to_str,
    "updateAt": _parse_update_at,
    "usage": _to_str,
    "version": _to_str,
}

DATASET_DDL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS dataset (
        id                   BIGSERIAL PRIMARY KEY,
        _id                  VARCHAR(64)  NOT NULL,
        _class               VARCHAR(128),
        corpus_type          VARCHAR(64),
        cstr                 VARCHAR(128),
        description          TEXT,
        field                VARCHAR(64),
        file_number          INTEGER,
        geographic_coverage  VARCHAR(128),
        keywords             TEXT,
        language             VARCHAR(64),
        number               BIGINT,
        publisher            VARCHAR(128),
        raw_format           VARCHAR(128),
        size                 BIGINT,
        source               VARCHAR(128),
        status               INTEGER,
        temporal             VARCHAR(64),
        title                VARCHAR(512),
        type                 VARCHAR(64),
        update_at            TIMESTAMP,
        usage                TEXT,
        version              VARCHAR(32),
        download_path        VARCHAR(512),
        is_deleted           INTEGER NOT NULL DEFAULT 0,
        create_time          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        update_time          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT uk_dataset__id UNIQUE (_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_dataset_title ON dataset (title)",
    "CREATE INDEX IF NOT EXISTS idx_dataset_field ON dataset (field)",
    "CREATE INDEX IF NOT EXISTS idx_dataset_corpus_type ON dataset (corpus_type)",
    "CREATE INDEX IF NOT EXISTS idx_dataset_is_deleted ON dataset (is_deleted)",
    # 旧表增量迁移：download_path 字段（CREATE TABLE IF NOT EXISTS 不会对已存在的表加列）
    "ALTER TABLE dataset ADD COLUMN IF NOT EXISTS download_path VARCHAR(512)",
]


def init_dataset_table() -> None:
    """创建 dataset 表及其索引（幂等，可重复执行）。

    注意：为规避 PostgreSQL 对未加引号标识符自动转小写的问题，
    所有业务列名统一使用 snake_case 小写（如 corpus_type、file_number）。
    若存在旧表（camelCase 被折叠成全小写的历史表），会先 DROP 再重建，
    随后 init_dataset_from_csv 会重新灌入数据，整体安全。
    """
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                # 先 DROP 旧表，保证列名从根源上对齐 snake_case
                for ddl in DATASET_DDL_STATEMENTS:
                    cursor.execute(ddl)
    log.info("dataset table initialized (dropped if existed, recreated with snake_case columns)")

    init_dataset_from_csv()


def _resolve_csv_path(csv_path: Optional[str]) -> str:
    """解析 CSV 路径：优先使用传入参数，否则回退到默认 workspace/menu/化学化工.csv。"""
    if csv_path:
        return csv_path
    return os.path.join(PROJECT_ROOT, "workspace", "menu", "化学化工.csv")


def _build_dataset_file_suffix_map() -> dict[str, str]:
    """扫描 workspace/dataset 目录，建立 文件主名(小写) → 后缀 的映射（仅文件，不含文件夹）。"""
    if not os.path.isdir(DATASET_FILE_ABS_DIR):
        return {}
    mapping: dict[str, str] = {}
    for name in os.listdir(DATASET_FILE_ABS_DIR):
        full_path = os.path.join(DATASET_FILE_ABS_DIR, name)
        if not os.path.isfile(full_path):
            continue
        stem, ext = os.path.splitext(name)
        if stem and ext:
            mapping[stem.lower()] = ext
    return mapping


def _detect_csv_encoding(path: str) -> str:
    """探测 CSV 文件编码：utf-8-sig 优先，解码失败回退 gb18030（GBK 超集）。"""
    with open(path, "rb") as f:
        sample = f.read(65536)
    try:
        sample.decode("utf-8-sig")
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "gb18030"


def _normalize_row(row: dict[str, str]) -> dict[str, object]:
    """将 CSV DictReader 的一行数据按字段类型进行转换。"""
    normalized: dict[str, object] = {}
    for col in CSV_COLUMNS:
        raw = row.get(col, "")
        converter = FIELD_CONVERTERS.get(col, _to_str)
        normalized[col] = converter(raw)
    return normalized


def init_dataset_from_csv(csv_path: Optional[str] = None) -> int:
    """从 CSV 文件向 dataset 表进行 upsert 初始化（基于 _id 冲突覆盖）。

    幂等：重复调用时，已存在记录会被更新，不存在的会被插入。
    空字符串会被统一当作 NULL 写入数据库。

    Args:
        csv_path: CSV 文件路径。若为 None 则使用默认 workspace/menu/化学化工.csv。

    Returns:
        本次处理的记录数（成功 upsert 的行数）。
    """
    path = _resolve_csv_path(csv_path)
    if not os.path.isfile(path):
        log.warning("dataset csv not found: %s, skip init_dataset_from_csv", path)
        return 0

    rows: list[dict[str, object]] = []
    with open(path, "r", encoding=_detect_csv_encoding(path), newline="") as f:
        reader = csv.DictReader(f)
        for raw_row in reader:
            # 跳过完全空的行
            if not any((v or "").strip() for v in raw_row.values()):
                continue
            normalized = _normalize_row(raw_row)
            if not normalized.get("_id"):
                log.warning("dataset csv: skip row without _id: %s", raw_row)
                continue
            rows.append(normalized)

    if not rows:
        log.info("dataset csv is empty: %s", path)
        return 0

    # 计算 download_path：仅存文件名 <cstr><后缀>（默认即位于 workspace/dataset 目录下）
    # 后缀依据 workspace/dataset 下实际存在的同名文件补齐（主名不区分大小写），未找到则置空
    suffix_map = _build_dataset_file_suffix_map()
    for row in rows:
        cstr_value = str(row.get("cstr") or "").strip()
        ext = suffix_map.get(cstr_value.lower()) if cstr_value else None
        row["download_path"] = f"{cstr_value}{ext}" if (cstr_value and ext) else None

    # 构造 UPSERT 语句：ON CONFLICT (_id) DO UPDATE SET ...
    # 注意：DB_COLUMNS 已全为 snake_case 小写，不需要加双引号，避免 PostgreSQL 大小写折叠问题
    insert_db_columns = DB_COLUMNS + ["download_path"]
    insert_cols_sql = ", ".join(insert_db_columns)
    placeholders = ", ".join(["%s"] * len(insert_db_columns))
    update_pairs_sql = ", ".join(
        f"{c} = EXCLUDED.{c}" for c in insert_db_columns if c != "_id"
    )

    upsert_sql = f"""
        INSERT INTO dataset ({insert_cols_sql})
        VALUES ({placeholders})
        ON CONFLICT (_id) DO UPDATE SET
            {update_pairs_sql},
            update_time = CURRENT_TIMESTAMP,
            is_deleted = 0
    """

    total = 0
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                for row in rows:
                    # row 的 key 是 CSV 列名，按 CSV_COLUMNS 顺序取值（与 DB_COLUMNS 一一对应），末尾追加 download_path
                    values = tuple(row[c] for c in CSV_COLUMNS) + (row["download_path"],)
                    cursor.execute(upsert_sql, values)
                    total += 1

    log.info("dataset init from csv: upserted %d rows from %s", total, path)
    return total


def list_datasets_by_condition(
    page: int = 1,
    page_size: int = 20,
    keyword: Optional[str] = None,
    field: Optional[str] = None,
    corpus_type: Optional[str] = None,
    title: Optional[str] = None,
    publisher: Optional[str] = None,
    source: Optional[str] = None,
    dataset_type: Optional[str] = None,
) -> dict:
    """分页查询未被删除的 dataset。

    筛选条件：keyword 模糊匹配 title/cstr/source；field、corpus_type、
    publisher、source、type 精确匹配，均可为空。title 作为旧参数保留。
    排序：download_path 非空的记录优先排在前面，其余按 id 升序稳定排序。

    Returns:
        {"total": int, "page": int, "page_size": int, "data": [row_dict, ...]}
    """
    conditions = ["is_deleted = 0"]
    params: list = []

    if keyword:
        conditions.append("(title ILIKE %s OR cstr ILIKE %s OR source ILIKE %s)")
        keyword_pattern = f"%{keyword}%"
        params.extend([keyword_pattern, keyword_pattern, keyword_pattern])
    if field:
        conditions.append("field = %s")
        params.append(field)
    if corpus_type:
        conditions.append("corpus_type = %s")
        params.append(corpus_type)
    if title:
        conditions.append("title ILIKE %s")
        params.append(f"%{title}%")
    if publisher:
        conditions.append("publisher = %s")
        params.append(publisher)
    if source:
        conditions.append("source = %s")
        params.append(source)
    if dataset_type:
        conditions.append("type = %s")
        params.append(dataset_type)

    where = " AND ".join(conditions)
    order_sql = (
        "ORDER BY CASE WHEN COALESCE(download_path, '') <> '' THEN 0 ELSE 1 END ASC, id ASC"
    )

    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(f"SELECT COUNT(*) AS total FROM dataset WHERE {where}", params)
            total = cursor.fetchone()["total"]

            offset = (page - 1) * page_size
            cursor.execute(
                f"SELECT * FROM dataset WHERE {where} {order_sql} LIMIT %s OFFSET %s",
                params + [page_size, offset],
            )
            rows = cursor.fetchall()

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "data": [dict(r) for r in rows],
    }


def get_dataset_by_cstr(cstr: str) -> Optional[dict]:
    """按 cstr 查询未被删除的 dataset 详情，找不到返回 None。"""
    normalized = (cstr or "").strip()
    if not normalized:
        return None
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                "SELECT * FROM dataset WHERE cstr = %s AND is_deleted = 0",
                (normalized,),
            )
            row = cursor.fetchone()
    return dict(row) if row else None
