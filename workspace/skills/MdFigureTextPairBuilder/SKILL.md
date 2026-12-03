---
name: MdFigureTextPairBuilder
description: "解析 ZIP 包内 Markdown 论文中的图片引用、图注与文内引用，按图片尺寸/图注/引用规则过滤后输出 Parquet 结果 ZIP。当用户需要从 Markdown 论文生产图文对、抽取图注与文内引用时使用此 skill。"
name_zh: "MD论文图文对生产"
version: 1.0.0
tag: "数据抽取"
input_params:
  - name: input_zip
    name_zh: "输入ZIP路径"
    role: input_data
    type: file
    required: true
    description: "包含 Markdown 论文与图片的 ZIP 包，图片相对路径与 md 中引用一致"
  - name: output_zip
    name_zh: "输出ZIP路径"
    role: output_data
    type: file
    required: true
    description: "全部图文对 Parquet 文件打包后的 ZIP 路径"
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
    name_zh: "图文对结果ZIP"
    role: output_data
    type: file
    description: "包含 part-0000.parquet 等图文对文件的 ZIP 压缩包"
publisher: COMMUNITY
---

# MD Figure Text Pair Builder 技能

## 功能说明

解析 ZIP 包内 Markdown 论文中的图片引用、图注与文内引用，按图片尺寸/图注/引用规则过滤后输出 Parquet 结果 ZIP。当用户需要从 Markdown 论文生产图文对、抽取图注与文内引用时使用此 skill。

## 触发条件

- DAG 类型：数据抽取
- 当用户提到“MD论文图文对生产”时优先考虑使用此技能。
- 当用户提到“Markdown图注提取”时优先考虑使用此技能。
- 当用户提到“论文图片引用抽取”时优先考虑使用此技能。

## 核心功能

- 解压输入 ZIP，自动发现包内全部 Markdown 文件，图片按 md 内相对路径定位
- 解析 Markdown 中的图片引用，按图片后一行优先、前一行兜底配对图注，并用图号正则校验
- 把正文重组成段落，按图号检索文内引用段落，输出 inline_references
- 从解压后的图片读取真实宽高，写入 img_width / img_height
- 按最小边长、最大纵横比、图注单词数或引用段落数过滤图文对
- 按 paper_id 边界切分 Parquet，附加 batch_id，并把全部 Parquet 打包为输出 ZIP

## 处理逻辑

- 校验并安全解压输入 ZIP（拒绝绝对路径、目录穿越、加密包与软链接）
- 递归查找包内全部 `.md` 文件，按相对路径排序，逐个作为一篇论文处理
- 识别 `![]()` 图片引用及其出现顺序；图片路径相对于 md 所在目录解析
- 为每张图匹配图注：图片下一行优先、上一行兜底，图注需能解析出 Figure N / 图N
- 跳过标题、列表、公式、表格与图片行，把正文合并成段落，按图号检索引用段落
- 从解压后的图片读取宽高，按最小边长、纵横比、图注 token 数或引用段落数过滤
- 按 paper_id 边界攒行，写出 part-0000.parquet 等文件并打包进输出 ZIP
- `graphic_ref` 使用图片相对 ZIP 根目录的路径，便于解压后直接定位

## 支持的文件格式

- ZIP（输入：Markdown + 图片）
- Markdown（.md 论文）
- Parquet（图文对输出，打包在 ZIP 内）

## 使用方法

```bash
python scripts/run_md_figure_text_pair.py --input_zip <input_zip> --output_zip <output_zip> [--min_image_edge <min_image_edge>] [--max_aspect_ratio <max_aspect_ratio>] [--min_caption_tokens <min_caption_tokens>] [--min_inline_references <min_inline_references>] [--min_rows_per_file <min_rows_per_file>] [--file_prefix <file_prefix>]
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_zip | file | 是 | - | 包含 Markdown 论文与图片的 ZIP 包，图片相对路径与 md 中引用一致 |
| output_zip | file | 是 | - | 全部图文对 Parquet 文件打包后的 ZIP 路径 |
| min_image_edge | integer | 否 | 200 | 图片宽高都不得小于该值（像素） |
| max_aspect_ratio | number | 否 | 3 | 允许的最大长宽比，用于过滤横幅、长条图 |
| min_caption_tokens | integer | 否 | 10 | 图注单词数下限 |
| min_inline_references | integer | 否 | 1 | 正文引用该图的段落数下限 |
| min_rows_per_file | integer | 否 | 5000 | Parquet 单文件的最少行数，仅按 paper_id 边界切分 |
| file_prefix | string | 否 | part | 产物文件名前缀，同时作为 batch_id 前缀 |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_zip | file | - | 包含 part-0000.parquet 等图文对文件的 ZIP 压缩包 |

## 示例

### 本地样例调用

```bash
python scripts/run_md_figure_text_pair.py --input_zip papers.zip --output_zip pairs.zip --min_image_edge 200 --max_aspect_ratio 3 --min_caption_tokens 10 --min_inline_references 1 --min_rows_per_file 5000 --file_prefix part
```

## 输出结构

```text
pairs.zip
  part-0000.parquet
  part-0001.parquet   # 记录数达到 min_rows_per_file 且跨过 paper_id 边界时才会出现
```

## 依赖

- Python 3.x
- Pillow
- pyarrow

## 安装依赖

```bash
pip install Pillow pyarrow
```

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 输入 ZIP 内可以有多个 md 与多层目录；图片按 md 所在目录的相对路径解析。
- `graphic_ref` 输出为图片相对 ZIP 根目录的路径，不是解压临时目录的绝对路径。
- 输出永远是 ZIP；当数据量较大或包含多篇论文时，内部可能出现多个 Parquet 文件。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
