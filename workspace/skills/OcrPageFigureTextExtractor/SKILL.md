---
name: OcrPageFigureTextExtractor
description: "读取 OCR JSON（支持 .json/.json.gz，按文件内容自动识别 gzip）和对应 PDF 路径，按页保留正文、图表与公式，合并每页内容 bbox，输出页面级图文对 JSONL。当用户需要从 OCR 结果生成页面级图文对时使用此 skill。"
name_zh: "OCR页面图文对提取"
version: 1.0.0
tag: "数据抽取"
input_params:
  - name: ocr_json_path
    name_zh: "OCR JSON路径"
    role: input_data
    type: file
    required: true
    description: "OCR 结果文件路径，支持 .json 和 .json.gz，按文件内容自动识别 gzip"
  - name: pdf_path
    name_zh: "对应PDF路径"
    role: input_data
    type: file
    required: true
    description: "OCR 对应的 PDF 文件路径，用于后续截图与页面尺寸校验"
  - name: paper_id
    name_zh: "论文ID"
    role: data
    type: string
    required: false
    default: ""
    description: "论文 ID，默认取 PDF 文件名去后缀"
  - name: subject
    name_zh: "学科分类"
    role: data
    type: string
    required: false
    default: ""
    description: "写入 Parquet 的学科分类，默认空"
  - name: output_jsonl
    name_zh: "输出JSONL路径"
    role: output_data
    type: jsonl_file
    required: true
    description: "页面级图文对 JSONL，包含 figures 截图参数与 parquet_records"
output_params:
  - name: output_jsonl
    name_zh: "OCR页面图文对JSONL"
    role: output_data
    type: jsonl_file
    description: "包含 paper_id、figures、parquet_records、processing_success 等字段"
---

# OCR Page Figure Text Pair Extractor 技能

## 功能说明

读取 OCR JSON（支持 .json/.json.gz）和对应 PDF 路径，按页保留正文、图表与公式，合并每页内容 bbox，输出页面级图文对 JSONL。当用户需要从 OCR 结果生成页面级图文对时使用此 skill。

## 触发条件

- DAG 类型：数据抽取
- 当用户提到“OCR页面图文对提取”时优先考虑使用此技能。
- 当用户提到“OCR页面提取”时优先考虑使用此技能。
- 当用户提到“页面级图文对”时优先考虑使用此技能。

## 核心功能

- 支持 .json 与 .json.gz OCR 结果
- 按页过滤 header/footer/page_number/page_info/aside_text 等噪声
- figure/chart/figure_group 统一写成 <figure>
- table/table_continue 保留表格 HTML
- formula_isolated 写成 $$...$$
- 合并每页保留元素的 bbox，作为截图参数
- 输出页面级 parquet_records 与 figures 截图清单

## 处理逻辑

- 读取 OCR JSON 的 pages 数组
- 每页按 order 排序，跳过 is_child 子元素与噪声类型
- 拼接页面正文、图表、表格和公式
- 计算保留元素 bbox 的并集，取整后作为截图框
- 每页一条记录，pair_id 取 OCR 页 id，graphic_ref 为 <pair_id>.jpg
- 输出一行论文级 JSONL，figures 中包含 PDF 路径与逐页截图参数

## 支持的文件格式

- JSON
- JSON.GZ
- PDF
- JSONL（输出）

## 使用方法

```bash
python scripts/run_ocr_page_figure_text_extractor.py --ocr_json_path <ocr_json_path> --pdf_path <pdf_path> [--paper_id <paper_id>] [--subject <subject>] --output_jsonl <output_jsonl>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| ocr_json_path | file | 是 | - | OCR 结果文件路径，支持 .json 和 .json.gz |
| pdf_path | file | 是 | - | OCR 对应的 PDF 文件路径，用于后续截图与页面尺寸校验 |
| paper_id | string | 否 |  | 论文 ID，默认取 PDF 文件名去后缀 |
| subject | string | 否 |  | 写入 Parquet 的学科分类，默认空 |
| output_jsonl | jsonl_file | 是 | - | 页面级图文对 JSONL，包含 figures 截图参数与 parquet_records |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_jsonl | jsonl_file | - | 包含 paper_id、figures、parquet_records、processing_success 等字段 |

## 示例

### 单篇论文调用

```bash
python scripts/run_ocr_page_figure_text_extractor.py --ocr_json_path 2.json.gz --pdf_path PMC10001348.pdf --output_jsonl ocr_pages.jsonl
```

## 输出结构

output.jsonl
  一行论文：paper_id、paper_info、parsed_path、pdf_path、figures、parquet_records、processing_success、processing_error

## 依赖

- Python 3.x
- 标准库 gzip/json

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
