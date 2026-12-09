---
name: PmcNxmlFigureTextExtractor
description: "解压输入 ZIP，解析其中的 PMC NXML 论文，抽取 fig 图注、图号和 rid 文内引用，读取图片尺寸，输出每篇论文一行的 JSONL。当用户需要从 PMC/NXML 论文提取图文对时使用此 skill。"
name_zh: "NXML图文对提取"
version: 1.0.0
tag: "数据抽取"
input_params:
  - name: input_zip
    name_zh: "输入ZIP路径"
    role: input_data
    type: file
    required: true
    description: "包含 PMC NXML 与图片的 ZIP 包，可包含一个或多个论文目录"
  - name: output_jsonl
    name_zh: "输出JSONL路径"
    role: output_data
    type: jsonl_file
    required: true
    description: "每篇论文一行的提取结果 JSONL，包含 figures 与 parquet_records"
output_params:
  - name: output_jsonl
    name_zh: "NXML图文对提取结果JSONL"
    role: output_data
    type: jsonl_file
    description: "包含 paper_id、paper_info、location、figures、parquet_records、processing_success 等字段"
---

# PMC NXML Figure Text Pair Extractor 技能

## 功能说明

解压输入 ZIP，解析其中的 PMC NXML 论文，抽取 fig 图注、图号和 rid 文内引用，读取图片尺寸，输出每篇论文一行的 JSONL。当用户需要从 PMC/NXML 论文提取图文对时使用此 skill。

## 触发条件

- DAG 类型：数据抽取
- 当用户提到“NXML图文对提取”时优先考虑使用此技能。
- 当用户提到“PMC图文对提取”时优先考虑使用此技能。
- 当用户提到“NXML图注引用抽取”时优先考虑使用此技能。

## 核心功能

- 解析 NXML 的 fig、caption、label 与 graphic 节点
- 按正文 xref 的 rid 精确匹配文内引用段落
- 读取本地 JPG/PNG/GIF 图片真实宽高
- 图注中的 sup/sub 转为 $^{...}$ / $_{...}$
- 输出 figures 与 parquet_records 两个字符串化 JSON 字段

## 处理逻辑

- 安全解压输入 ZIP，递归发现全部 .nxml 文件
- 以 NXML 所在目录作为论文目录，解析 article-id、fig、caption、graphic 与 body 段落
- 按 graphic 名在同目录定位图片并读取宽高
- 每篇论文写一行 JSONL，失败论文写 processing_success=false 与错误原因

## 支持的文件格式

- ZIP
- NXML
- JPG
- PNG
- GIF
- JSONL（输出）

## 使用方法

```bash
python scripts/run_pmc_nxml_figure_text_extractor.py --input_zip <input_zip> --output_jsonl <output_jsonl>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_zip | file | 是 | - | 包含 PMC NXML 与图片的 ZIP 包，可包含一个或多个论文目录 |
| output_jsonl | jsonl_file | 是 | - | 每篇论文一行的提取结果 JSONL，包含 figures 与 parquet_records |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_jsonl | jsonl_file | - | 包含 paper_id、paper_info、location、figures、parquet_records、processing_success 等字段 |

## 示例

### 本地样例调用

```bash
python scripts/run_pmc_nxml_figure_text_extractor.py --input_zip pmc_papers.zip --output_jsonl pmc_raw.jsonl
```

## 输出结构

output.jsonl
  每行一篇论文：paper_id、paper_info、location、figures、parquet_records、processing_success、processing_error

## 依赖

- Python 3.x
- lxml
- Pillow

## 安装依赖

```bash
pip install lxml Pillow
```

## 注意事项

- ZIP 内每篇论文目录必须包含且仅包含一个 `.nxml`；图片放在 NXML 同目录，文件名与 `<graphic>` 的 href 一致。
- 不需要 `input.jsonl`、PDF 或 GIF 副本；只有 JPG/PNG 缺失时才会回退到 GIF。
- `graphic_ref` 输出为相对 ZIP 根目录的路径，例如 `PMC10000481/cancers-15-01443-g001.jpg`。
- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
