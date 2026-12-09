# OCR论文公式图文对生产管线 说明文档

## 1. 流水线基本信息

| 项目 | 填写内容 |
| :--- | :--- |
| 流水线模板名称 | OCR论文公式图文对生产管线 |
| 流水线模板类型 | 数据提取 |
| 适用场景 | 已有 OCR 结构化解析结果的 PDF 论文批量加工，把“公式—编号—文内引用”整理成公式图文对数据。 |
| 输入数据类型 | OCR JSON（`.json` / `.json.gz`）+ 对应 PDF |
| 输出数据类型 | 公式 JPEG ZIP + Parquet ZIP |

## 2. 管线简介

### 2.1 一句话说明

本管线用于 OCR 解析后的 PDF 论文，通过 **OCR公式图文对提取 → 图文对PDF截图 → 图文对批量存储** 三步，生成“公式图像 + 公式 LaTeX + 文内引用”的 Parquet 数据集及配套 JPEG。

### 2.2 能解决什么问题

- 公式与编号自动配对：先看 bbox 包含关系，再按阅读顺序相邻与历史多数原则配对。
- 公式内容原样保留：直接使用 OCR 识别出的 LaTeX，不做二次识别。
- 文内引用挖掘：支持 `formula` / `equation` / `eq.` / `expression` / `式` / `方程`，以及 `eqs. (1)-(3)`、`式(1)、(2)` 等列表与范围写法。
- 免标注截图：按公式 bbox 从 PDF 原页裁切 JPEG。
- 按论文边界批量产出 Parquet。

### 2.3 不适用场景

- 没有 OCR 公式语义：OCR 必须标注 `formula_isolated` / `formula_caption`。
- 没有编号的公式：当前实现只保留能匹配到编号的公式。
- 需要公式所在段落文本：当前实现中该字段不可用。
- 需要对象存储直读直写：当前版本只处理文件。

## 3. 输入数据说明

### 3.1 输入数据要求

| 项目 | 填写内容 |
| :--- | :--- |
| 输入形式 | 两个确定文件路径 |
| OCR JSON | 支持 `.json`、`.json.gz`，按文件内容自动识别 gzip |
| PDF | 与 OCR 对应的 PDF，必须以 `.pdf` 结尾 |
| OCR JSON 结构 | 含 `pages[]`，每个 page 含 `page_index`、`width`、`height`、`elements[]` |
| 公式元素 | `semantic_type=formula_isolated`，`content` 为 LaTeX |
| 编号元素 | `semantic_type=formula_caption`，`content` 如 `(1)` |
| 不需要 | 论文目录、`metadata.parquet`、`input.jsonl` |
| 数据量建议 | 先用 1 篇论文确认公式条数与截图效果，再批量 |

### 3.2 输入数据示例

```text
--ocr_json_path ...\ocr_result.json.gz
--pdf_path      ...\paper.pdf
```

参数说明：

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `ocr_json_path` | 文件路径 | 无 | OCR JSON / JSON.GZ |
| `pdf_path` | 文件路径 | 无 | 对应 PDF |
| `paper_id` | 字符串 | 空 | 默认取 PDF 文件名去后缀 |
| `subject` | 字符串 | 空 | 写入 Parquet 的学科分类 |

## 4. 输出数据说明

### 4.1 输出结果说明

| 项目 | 填写内容 |
| :--- | :--- |
| 输出形式 | 两个 ZIP：公式图片 ZIP + Parquet ZIP |
| 公式图片 | JPEG，RGB，quality=100 |
| Parquet | 每个公式一行，snappy 压缩 |
| 文件名 | 图片文件名为公式元素 id + `.jpg` |
| 是否生成记录 | 是；公式级 `parquet_records` |

### 4.2 输出字段说明

| 字段 | 含义 | 类型 |
| :--- | :--- | :--- |
| `paper_id` | 论文 ID，默认 PDF 文件名去后缀 | string |
| `pair_id` | 公式 ID，取 OCR 公式元素 id | string |
| `graphic_ref` | 公式图片文件名，如 `<formula_id>.jpg` | string |
| `formula_caption` | 公式编号；当前实现恒为空串 | string |
| `formula_paragraph` | 公式所在段落；当前实现恒为空串 | string |
| `formula_latex` | 公式 LaTeX 源码 | string |
| `img_width` | 公式 bbox 宽度 | int |
| `img_height` | 公式 bbox 高度 | int |
| `paragraph_tokens` | 公式所在段落 token 数；当前实现恒为 0 | int |
| `inline_reference_num` | 引用该公式的段落数 | int |
| `inline_references` | 引用段落列表（字符串化） | string |
| `subject` | 学科分类 | string |
| `batch_id` | Parquet 文件标识 | string |

### 4.3 输出示例

```json
{
  "paper_id": "paper001",
  "pair_id": "formula-001",
  "graphic_ref": "formula-001.jpg",
  "formula_caption": "",
  "formula_paragraph": "",
  "formula_latex": "PSI=\\frac{\\text{Protein in filtrate, \\%} ...",
  "img_width": 1250,
  "img_height": 117,
  "paragraph_tokens": 0,
  "inline_reference_num": 1,
  "inline_references": "['... Equation (1):']",
  "subject": "",
  "batch_id": "part-0000"
}
```

## 5. 管线处理流程

### 5.1 流程概览

```text
【输入】OCR JSON + PDF
        │
        ▼
① OCR公式图文对提取
   找 formula_isolated / formula_caption → 配对编号 → 检索引用 → 计算 bbox
        │
        ▼
② 图文对PDF截图
   按 OCR 页宽高渲染 PDF → 按公式 bbox 裁切 → JPEG
        │
        ▼
③ 图文对批量存储
   公式记录 → Parquet（formula schema）→ 打包 ZIP
        │
        ▼
【输出】公式 JPEG ZIP + Parquet ZIP
```

### 5.2 算子列表

| 序号 | 算子名称 | 算子标签 | 是否必需 | 主要作用 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | OCR公式图文对提取 | 数据抽取 | 是 | 抽取公式、编号与文内引用，计算截图 bbox。 |
| 2 | 图文对PDF截图 | 数据抽取 | 是 | 按 bbox 从 PDF 原页裁切公式 JPEG。 |
| 3 | 图文对批量存储 | 格式转换 | 是 | 公式记录写成 Parquet 并打包 ZIP。 |

## 6. 算子详细说明

### 6.1 OCR公式图文对提取（`OcrFormulaFigureTextExtractor`）

| 参数 | 类型 | 默认值 | 必填 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `ocr_json_path` | 文件路径 | 无 | 是 | OCR JSON / JSON.GZ |
| `pdf_path` | 文件路径 | 无 | 是 | 对应 PDF |
| `paper_id` | 字符串 | 空 | 否 | 论文 ID，默认 PDF 文件名 |
| `subject` | 字符串 | 空 | 否 | 学科分类 |
| `output_jsonl` | JSONL 文件 | 无 | 是 | 公式级记录与截图参数 |

处理规则：

- 候选公式：`semantic_type=formula_isolated`；候选编号：`formula_caption`。
- 配对顺序：bbox 包含关系（重叠 > 90%）优先；否则按阅读顺序相邻，并使用此前出现过的排列顺序多数原则。
- 编号规范化：去除外层括号与空白，如 `(1)` → `1`。
- 必须匹配到编号；未匹配的公式会被丢弃。
- 引用检索：英文 `formula` / `equation` / `eq.` / `expression`，中文 `式` / `方程`；支持列表与范围写法。
- `pair_id` 取公式元素 id，`graphic_ref` 为 `<id>.jpg`。
- `formula_caption` / `formula_paragraph` 固定为空串，`paragraph_tokens` 固定为 0。

### 6.2 图文对PDF截图（`PdfBboxCropper`）

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `pdf_path` | 文件路径 | 无 | 同一个 PDF |
| `input_jsonl` | JSONL 文件 | 无 | 第 1 步输出，内部读取 `figures` |
| `output_zip` | ZIP 文件 | 无 | 公式图片 ZIP |
| `padding` | 整数 | `0` | 公式建议 2~4，避免上下标/积分号被切 |

建议使用 `padding=3`，避免上下标或积分号被切。

### 6.3 图文对批量存储（`ImageTextPairBatchStore`）

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `input_jsonl` | JSONL 文件 | 无 | 第 1 步输出（不是第 2 步） |
| `output_zip` | ZIP 文件 | 无 | Parquet ZIP |
| `min_rows_per_file` | 整数 | `5000` | 单文件最少行数；公式行体积小，可调大 |
| `file_prefix` | 字符串 | `part` | 文件名前缀与 `batch_id` 前缀 |

存储算子按 `formula_latex` 自动识别公式 schema。

## 7. 文件约定

| 项目 | 当前版本 |
| :--- | :--- |
| 输入 | OCR JSON + PDF 两个文件路径 |
| PDF/图像 | 文件 / ZIP |
| 输出 | 两个 ZIP（公式图片 + Parquet） |
| 账号密钥 | 不需要 |
| 学科分类 | 默认空，可传 `subject` |
| 质量过滤 | 不串基础过滤 |
