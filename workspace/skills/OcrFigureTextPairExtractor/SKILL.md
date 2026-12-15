---
name: OcrFigureTextPairExtractor
description: "读取 OCR JSON（支持 .json/.json.gz，按内容自动识别 gzip）和对应 PDF 路径，抽取 figure/chart/figure_group 元素并与 figure_caption 配对，解析图号并检索文内引用，输出图像级图文对 JSONL。当用户需要从 OCR 结果生成论文图像图文对时使用此 skill。"
name_zh: "OCR图文对提取"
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
    description: "OCR 对应的 PDF 文件路径，用于后续图像截图"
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
    description: "图像级图文对 JSONL，包含 figures 截图参数与 parquet_records"
output_params:
  - name: output_jsonl
    name_zh: "OCR图文对JSONL"
    role: output_data
    type: jsonl_file
    description: "包含 paper_id、figures、parquet_records、processing_success 等字段"
---

# OCR Figure Text Pair Extractor 技能

## 功能说明

读取 OCR JSON（支持 .json/.json.gz，按内容自动识别 gzip）和对应 PDF 路径，抽取 figure/chart/figure_group 元素并与 figure_caption 配对，解析图号并检索文内引用，输出图像级图文对 JSONL。当用户需要从 OCR 结果生成论文图像图文对时使用此 skill。

## 触发条件

- DAG 类型：数据抽取
- 当用户提到“OCR图文对提取”时优先考虑使用此技能。
- 当用户提到“OCR图像图文对”时优先考虑使用此技能。
- 当用户提到“论文图像图文对”时优先考虑使用此技能。

## 核心功能

- 支持 .json、.json.gz 及按文件头自动识别 gzip
- 抽取 figure/chart/figure_group 图像元素与 figure_caption
- 优先使用图元素自带 caption，否则按阅读顺序相邻、bbox 最近边距离配对
- 解析 Figure 1、Fig. 2a、Figs. 1-3、图1-4 等图号写法
- 全文检索 fig/figure/figs/图 关键词的引用段落，并剔除与图注重复的段落
- 输出图注、截图 bbox、图像宽高、图注单词数与引用段落

## 处理逻辑

- 读取 OCR JSON 的 pages 数组，按 order 排序元素
- 收集 figure/chart/figure_group 与 figure_caption，跳过 is_child 子元素
- 图元素自带 caption 时直接使用，否则相邻优先、其次 bbox 最近边距离配对
- 检索全文 plain_text/abstract/section_title/title 中的图像引用
- 每个图像元素输出一条 parquet_records，pair_id 取图元素 id
- 输出一行论文级 JSONL，figures 中包含 PDF 路径与逐图截图参数

## 支持的文件格式

- JSON
- JSON.GZ
- PDF
- JSONL（输出）

## 使用方法

```bash
python scripts/run_ocr_figure_text_pair_extractor.py --ocr_json_path <ocr_json_path> --pdf_path <pdf_path> [--paper_id <paper_id>] [--subject <subject>] --output_jsonl <output_jsonl>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| ocr_json_path | file | 是 | - | OCR 结果文件路径，支持 .json 和 .json.gz，按文件内容自动识别 gzip |
| pdf_path | file | 是 | - | OCR 对应的 PDF 文件路径，用于后续图像截图 |
| paper_id | string | 否 |  | 论文 ID，默认取 PDF 文件名去后缀 |
| subject | string | 否 |  | 写入 Parquet 的学科分类，默认空 |
| output_jsonl | jsonl_file | 是 | - | 图像级图文对 JSONL，包含 figures 截图参数与 parquet_records |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_jsonl | jsonl_file | - | 包含 paper_id、figures、parquet_records、processing_success 等字段 |

## 示例

### 单篇论文调用

```bash
python scripts/run_ocr_figure_text_pair_extractor.py --ocr_json_path 2.json.gz --pdf_path PMC10001348.pdf --output_jsonl ocr_figures.jsonl
```

## 输出结构

output.jsonl
  一行论文：paper_id、paper_info、parsed_path、pdf_path、figures、parquet_records、processing_success、processing_error

## 依赖

- Python 3.x
- 标准库 gzip/json/re

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
