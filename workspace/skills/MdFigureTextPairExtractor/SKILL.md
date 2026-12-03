---
name: MdFigureTextPairExtractor
description: "解压输入 ZIP，解析 Markdown 论文中的图片引用、图注与文内引用，输出每篇论文一行的 JSONL。当用户需要从 Markdown 论文提取图文对、图注和文内引用时使用此 skill。"
name_zh: "MD图文对提取"
version: 1.0.0
tag: "数据抽取"
input_params:
  - name: input_zip
    name_zh: "输入ZIP路径"
    role: input_data
    type: file
    required: true
    description: "包含 Markdown 论文与图片的 ZIP 包，图片相对路径与 md 中引用一致"
  - name: output_jsonl
    name_zh: "输出JSONL路径"
    role: output_data
    type: jsonl_file
    required: true
    description: "每篇论文一行的提取结果 JSONL，包含 figures 与 parquet_records"
output_params:
  - name: output_jsonl
    name_zh: "图文对提取结果JSONL"
    role: output_data
    type: jsonl_file
    description: "包含 paper_id、figures、parquet_records、processing_success 等字段"
publisher: COMMUNITY
---

# MD Figure Text Pair Extractor 技能

## 功能说明

解压输入 ZIP，解析 Markdown 论文中的图片引用、图注与文内引用，输出每篇论文一行的 JSONL。当用户需要从 Markdown 论文提取图文对、图注和文内引用时使用此 skill。

## 触发条件

- DAG 类型：数据抽取
- 当用户提到“MD图文对提取”时优先考虑使用此技能。
- 当用户提到“Markdown图注配对”时优先考虑使用此技能。
- 当用户提到“论文文内引用抽取”时优先考虑使用此技能。

## 核心功能

- 安全解压输入 ZIP，自动递归发现全部 Markdown 文件
- 按图片后一行优先、前一行兜底配对图注，并用图号正则校验
- 把正文重组成段落，按图号检索文内引用
- 读取图片真实宽高并写入中间记录
- 输出 figures 与 parquet_records 两个字符串化 JSON 字段

## 处理逻辑

- 校验并安全解压 ZIP，拒绝绝对路径、目录穿越、加密包与软链接
- 逐篇读取 Markdown，识别 ![]() 图片引用及其出现顺序
- 为每张图匹配图注，提取图号并从正文检索引用段落
- 从解压后的图片读取宽高，生成 figures 与 parquet_records
- 每篇论文写一行 JSONL，失败论文写 processing_success=false 与错误原因

## 支持的文件格式

- ZIP
- Markdown
- JSONL

## 使用方法

```bash
python scripts/run_md_figure_text_pair_extractor.py --input_zip <input_zip> --output_jsonl <output_jsonl>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_zip | file | 是 | - | 包含 Markdown 论文与图片的 ZIP 包，图片相对路径与 md 中引用一致 |
| output_jsonl | jsonl_file | 是 | - | 每篇论文一行的提取结果 JSONL，包含 figures 与 parquet_records |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_jsonl | jsonl_file | - | 包含 paper_id、figures、parquet_records、processing_success 等字段 |

## 示例

### 本地样例调用

```bash
python scripts/run_md_figure_text_pair_extractor.py --input_zip papers.zip --output_jsonl pairs_raw.jsonl
```

## 输出结构

output.jsonl
  每行一篇论文：paper_id、paper_info、location、figures、parquet_records、processing_success、processing_error

## 依赖

- Python 3.x
- Pillow

## 安装依赖

```bash
pip install Pillow
```

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
