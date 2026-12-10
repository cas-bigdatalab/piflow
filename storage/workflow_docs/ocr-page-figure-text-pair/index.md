# OCR论文页面图文对生产管线 说明文档

## 1. 流水线基本信息

| 项目 | 填写内容 |
| :--- | :--- |
| 流水线模板名称 | OCR论文页面图文对生产管线 |
| 流水线模板类型 | 数据提取 |
| 适用场景 | 已有 OCR 结构化解析结果的 PDF 论文批量加工，把“页面图像—页面文本”整理成页面级图文对数据。 |
| 输入数据类型 | OCR JSON（`.json` / `.json.gz`）+ 对应 PDF |
| 输出数据类型 | 页面 JPEG ZIP + Parquet ZIP |

## 2. 管线简介

### 2.1 一句话说明

本管线用于 OCR 解析后的 PDF 论文，通过 **OCR页面图文对提取 → 图文对PDF截图 → 图文对批量存储** 三步，生成“页面图像 + 页面文本”的 Parquet 数据集及配套 JPEG。

### 2.2 能解决什么问题

- 页面级结构化：把 OCR 结果里的标题、正文、图表、表格、公式重组为页面文本。
- 免人工画框：按页面内容 bbox 并集，从 PDF 原页裁切页面图像。
- 保留图表信息：图表统一写成 `<figure>`，表格保留 HTML，公式写成 `$$...$$`。
- 批量产出：按论文边界写 Parquet，并附 `batch_id`。

### 2.3 不适用场景

- 没有 OCR 结果：只有 PDF 时无法使用。
- 需要公式/表格/图像专用字段：请使用对应的公式、表格、图像管线。
- 需要页面级精细排版分析：截图倍率跟随 OCR 页宽高。
- 需要对象存储直读直写：当前版本只处理文件。

## 3. 输入数据说明

### 3.1 输入数据要求

| 项目 | 填写内容 |
| :--- | :--- |
| 输入形式 | 两个确定文件路径 |
| OCR JSON | 支持 `.json`、`.json.gz`，按文件内容自动识别 gzip |
| PDF | 与 OCR 对应的 PDF，必须以 `.pdf` 结尾 |
| OCR JSON 结构 | 含 `pages[]`，每个 page 含 `page_index`、`width`、`height`、`elements[]` |
| 元素字段 | `semantic_type`、`bbox`、`content`、`order` |
| 不需要 | 论文目录、`metadata.parquet`、`input.jsonl` |
| 数据量建议 | 先用 1 篇论文验证页面文本与截图区域，再批量 |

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
| 输出形式 | 两个 ZIP：页面图片 ZIP + Parquet ZIP |
| 页面图片 | JPEG，RGB，quality=100 |
| Parquet | 每个页面一行，snappy 压缩 |
| 文件名 | 图片文件名为 OCR 页面 id + `.jpg` |
| 是否生成记录 | 是；页面级 `parquet_records` |

### 4.2 输出字段说明

| 字段 | 含义 | 类型 |
| :--- | :--- | :--- |
| `paper_id` | 论文 ID，默认 PDF 文件名去后缀 | string |
| `pair_id` | 页面 ID，取 OCR page id | string |
| `graphic_ref` | 页面图片文件名，如 `<page_id>.jpg` | string |
| `page_text` | 页面文本（标题、正文、图表、表格、公式） | string |
| `img_width` | 页面内容 bbox 宽度 | int |
| `img_height` | 页面内容 bbox 高度 | int |
| `page_tokens` | 页面文本单词数 | int |
| `subject` | 学科分类 | string |
| `batch_id` | Parquet 文件标识 | string |

### 4.3 输出示例

```json
{
  "paper_id": "paper001",
  "pair_id": "page-0001",
  "graphic_ref": "page-0001.jpg",
  "page_text": "...",
  "img_width": 2206,
  "img_height": 2802,
  "page_tokens": 596,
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
① OCR页面图文对提取
   过滤页眉页脚/页码等噪声 → 拼接页面文本 → 合并内容 bbox
        │
        ▼
② 图文对PDF截图
   按 OCR 页宽高渲染 PDF → 按 bbox 裁切 → JPEG
        │
        ▼
③ 图文对批量存储
   页面记录 → Parquet（page schema）→ 打包 ZIP
        │
        ▼
【输出】页面 JPEG ZIP + Parquet ZIP
```

### 5.2 算子列表

| 序号 | 算子名称 | 算子标签 | 是否必需 | 主要作用 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | OCR页面图文对提取 | 数据抽取 | 是 | 解析 OCR 页面，重组页面文本并计算截图 bbox。 |
| 2 | 图文对PDF截图 | 数据抽取 | 是 | 按 bbox 从 PDF 原页裁切页面 JPEG。 |
| 3 | 图文对批量存储 | 格式转换 | 是 | 页面记录写成 Parquet 并打包 ZIP。 |

## 6. 算子详细说明

### 6.1 OCR页面图文对提取（`OcrPageFigureTextExtractor`）

| 参数 | 类型 | 默认值 | 必填 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `ocr_json_path` | 文件路径 | 无 | 是 | OCR JSON / JSON.GZ |
| `pdf_path` | 文件路径 | 无 | 是 | 对应 PDF |
| `paper_id` | 字符串 | 空 | 否 | 论文 ID，默认 PDF 文件名 |
| `subject` | 字符串 | 空 | 否 | 学科分类 |
| `output_jsonl` | JSONL 文件 | 无 | 是 | 页面级记录与截图参数 |

处理规则：

- 过滤 `header`、`footer`、`page_number`、`page_info`、`aside_text` 等噪声。
- 保留元素按 `order` 排序，跳过 `is_child` 子元素。
- `figure` / `chart` / `figure_group` 写成 `<figure>`。
- `table` / `table_continue` 保留表格 HTML。
- `formula_isolated` 写成 `$$...$$`。
- 每页保留元素的 bbox 取并集，作为页面截图框。
- `pair_id` 取 OCR 页面 id，`graphic_ref` 为 `<pair_id>.jpg`。
- 页面没有有效内容时跳过。

### 6.2 图文对PDF截图（`PdfBboxCropper`）

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `pdf_path` | 文件路径 | 无 | 同一个 PDF |
| `input_jsonl` | JSONL 文件 | 无 | 第 1 步输出，内部读取 `figures` |
| `output_zip` | ZIP 文件 | 无 | 页面图片 ZIP |
| `padding` | 整数 | `0` | 页面截图建议保持 0，保证 Parquet 尺寸与图片一致 |

### 6.3 图文对批量存储（`ImageTextPairBatchStore`）

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `input_jsonl` | JSONL 文件 | 无 | 第 1 步输出（不是第 2 步） |
| `output_zip` | ZIP 文件 | 无 | Parquet ZIP |
| `min_rows_per_file` | 整数 | `5000` | 单文件最少行数 |
| `file_prefix` | 字符串 | `part` | 文件名前缀与 `batch_id` 前缀 |

存储算子按 `page_text` 自动识别页面 schema。

## 7. 文件约定

| 项目 | 当前版本 |
| :--- | :--- |
| 输入 | OCR JSON + PDF 两个文件路径 |
| PDF/图像 | 文件 / ZIP |
| 输出 | 两个 ZIP（页面图片 + Parquet） |
| 账号密钥 | 不需要 |
| 学科分类 | 默认空，可传 `subject` |
