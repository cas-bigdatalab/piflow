---
name: ImageTextPairBatchStore
description: "读取图文对 JSONL，按 paper_id 边界切分 Parquet 并附加 batch_id，最终把所有 Parquet 打包为输出 ZIP；自动识别图片、页面、公式、表格四种字段结构。当用户需要把图文对记录批量落成 Parquet 时使用此 skill。"
name_zh: "图文对批量存储"
version: 1.0.0
tag: "格式转换"
input_params:
  - name: input_jsonl
    name_zh: "输入JSONL路径"
    role: input_data
    type: jsonl_file
    required: true
    description: "图文对基础过滤输出的 JSONL"
  - name: output_zip
    name_zh: "输出ZIP路径"
    role: output_data
    type: file
    required: true
    description: "全部 Parquet 文件打包后的 ZIP 路径"
  - name: min_rows_per_file
    name_zh: "单文件最少行数"
    role: data
    type: integer
    required: false
    default: 5000
    description: "Parquet 单文件的最少行数，仅按 paper_id 边界切分"
  - name: file_prefix
    name_zh: "文件名前缀"
    role: data
    type: string
    required: false
    default: part
    description: "产物文件名前缀，同时作为 batch_id 前缀"
output_params:
  - name: output_zip
    name_zh: "图文对Parquet结果ZIP"
    role: output_data
    type: file
    description: "包含 part-0000.parquet 等文件的 ZIP 压缩包"
publisher: COMMUNITY
---

# Image Text Pair Batch Store 技能

## 功能说明

读取图文对 JSONL，按 paper_id 边界切分 Parquet 并附加 batch_id，最终把所有 Parquet 打包为输出 ZIP。当用户需要把图文对记录批量落成 Parquet 时使用此 skill。

## 触发条件

- DAG 类型：格式转换
- 当用户提到“图文对批量存储”时优先考虑使用此技能。
- 当用户提到“图文对Parquet落盘”时优先考虑使用此技能。
- 当用户提到“图文对分批存储”时优先考虑使用此技能。

## 核心功能

- 读取 JSONL 中的 parquet_records 并展开为行级记录
- 按 paper_id 边界攒行，凑够 min_rows_per_file 后切分
- 写出 snappy 压缩的 Parquet，并附加 batch_id
- 把所有 Parquet 打包为一个输出 ZIP

## 处理逻辑

- 逐行读取 JSONL，跳过 processing_success=false 或空记录
- 解析 parquet_records，按字段规范化为 Parquet 行
- 按记录字段自动判定结构：fig_caption→图片、page_text→页面、formula_latex→公式、table_html→表格
- 在 paper_id 边界切分批次，设置 batch_id
- 写 Parquet 到内存并作为条目写入输出 ZIP
- 没有可写记录时删除空 ZIP 并返回失败

## 支持的文件格式

- JSONL
- Parquet
- ZIP

## 使用方法

```bash
python scripts/run_image_text_pair_batch_store.py --input_jsonl <input_jsonl> --output_zip <output_zip> [--min_rows_per_file <min_rows_per_file>] [--file_prefix <file_prefix>]
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_jsonl | jsonl_file | 是 | - | 图文对基础过滤输出的 JSONL |
| output_zip | file | 是 | - | 全部 Parquet 文件打包后的 ZIP 路径 |
| min_rows_per_file | integer | 否 | 5000 | Parquet 单文件的最少行数，仅按 paper_id 边界切分 |
| file_prefix | string | 否 | part | 产物文件名前缀，同时作为 batch_id 前缀 |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_zip | file | - | 包含 part-0000.parquet 等文件的 ZIP 压缩包 |

## 示例

### 本地样例调用

```bash
python scripts/run_image_text_pair_batch_store.py --input_jsonl pairs_filtered.jsonl --output_zip pairs.zip --min_rows_per_file 5000 --file_prefix part
```

## 输出结构

output.zip
  part-0000.parquet
  part-0001.parquet

## 依赖

- Python 3.x
- pyarrow

## 安装依赖

```bash
pip install pyarrow
```

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
