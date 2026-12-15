---
name: ImageTextPairBaseFilter
description: "读取图文对提取结果 JSONL，按图片最小边长、最大纵横比、图注单词数或文内引用段落数过滤，并同步裁剪 figures。当用户需要对图文对做基础质量过滤时使用此 skill。"
name_zh: "图文对基础过滤"
version: 1.0.0
tag: "数据清洗"
input_params:
  - name: input_jsonl
    name_zh: "输入JSONL路径"
    role: input_data
    type: jsonl_file
    required: true
    description: "图文对提取输出的 JSONL，figures 为扁平列表（MD）或按页字典（OCR）均可"
  - name: output_jsonl
    name_zh: "输出JSONL路径"
    role: output_data
    type: jsonl_file
    required: true
    description: "过滤后的 JSONL，结构与输入一致"
  - name: min_image_edge
    name_zh: "图像最小边长"
    role: data
    type: integer
    required: false
    default: 200
    description: "图片宽高都不得小于该值（像素）"
  - name: max_aspect_ratio
    name_zh: "图像最大纵横比"
    role: data
    type: number
    required: false
    default: 3
    description: "允许的最大长宽比，用于过滤横幅、长条图"
  - name: min_caption_tokens
    name_zh: "图注最小单词数"
    role: data
    type: integer
    required: false
    default: 10
    description: "图注单词数下限"
  - name: min_inline_references
    name_zh: "最少文内引用段落数"
    role: data
    type: integer
    required: false
    default: 1
    description: "正文引用该图的段落数下限"
output_params:
  - name: output_jsonl
    name_zh: "过滤后JSONL"
    role: output_data
    type: jsonl_file
    description: "只保留通过过滤的 figures 与 parquet_records"
publisher: COMMUNITY
---

# Image Text Pair Base Filter 技能

## 功能说明

读取图文对提取结果 JSONL，按图片最小边长、最大纵横比、图注单词数或文内引用段落数过滤，并同步裁剪 figures。当用户需要对图文对做基础质量过滤时使用此 skill。

## 触发条件

- DAG 类型：数据清洗
- 当用户提到“图文对基础过滤”时优先考虑使用此技能。
- 当用户提到“图文对质量过滤”时优先考虑使用此技能。
- 当用户提到“小图过滤”时优先考虑使用此技能。

## 核心功能

- 按图片宽高、纵横比、图注 token 数与引用段落数过滤图文对
- 同步裁剪 parquet_records 与 figures，保持两者一致
- 兼容两种 figures 结构：MD 扁平列表、OCR 按页字典（按 graphic_ref 裁剪 pages[].images）
- 全部被过滤时将 processing_success 置为 false 并写入原因

## 处理逻辑

- 逐行读取提取结果 JSONL
- 解析 parquet_records 与 figures 字符串
- 对每条记录检查最小边长、纵横比、图注词数或引用段落数
- 只保留通过的记录及其对应 figures
- 回写 JSONL，保留 paper_id 与处理状态字段

## 支持的文件格式

- JSONL

## 使用方法

```bash
python scripts/run_image_text_pair_base_filter.py --input_jsonl <input_jsonl> --output_jsonl <output_jsonl> [--min_image_edge <min_image_edge>] [--max_aspect_ratio <max_aspect_ratio>] [--min_caption_tokens <min_caption_tokens>] [--min_inline_references <min_inline_references>]
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_jsonl | jsonl_file | 是 | - | MD图文对提取输出的 JSONL |
| output_jsonl | jsonl_file | 是 | - | 过滤后的 JSONL，结构与输入一致 |
| min_image_edge | integer | 否 | 200 | 图片宽高都不得小于该值（像素） |
| max_aspect_ratio | number | 否 | 3 | 允许的最大长宽比，用于过滤横幅、长条图 |
| min_caption_tokens | integer | 否 | 10 | 图注单词数下限 |
| min_inline_references | integer | 否 | 1 | 正文引用该图的段落数下限 |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_jsonl | jsonl_file | - | 只保留通过过滤的 figures 与 parquet_records |

## 示例

### 本地样例调用

```bash
python scripts/run_image_text_pair_base_filter.py --input_jsonl pairs_raw.jsonl --output_jsonl pairs_filtered.jsonl --min_image_edge 200 --max_aspect_ratio 3 --min_caption_tokens 10 --min_inline_references 1
```

## 输出结构

output.jsonl
  结构与输入一致，figures / parquet_records 中只保留通过过滤的记录

## 依赖

- Python 3.x

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
