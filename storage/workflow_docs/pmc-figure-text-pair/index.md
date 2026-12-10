# PMC论文图文对生产管线 说明文档

## 1. 流水线基本信息

| 项目 | 填写内容 |
| :--- | :--- |
| 流水线模板名称 | PMC论文图文对生产管线 |
| 流水线模板类型 | 数据提取 |
| 适用场景 | 已有 PMC 全文 NXML 与图片的论文批量加工，把“图片—图注—文内引用”整理成图文对数据。 |
| 输入数据类型 | 一个 ZIP 包，内含论文目录、`.nxml` 与对应图片 |
| 输出数据类型 | Parquet（图文对记录表）ZIP 包 |

## 2. 管线简介

### 2.1 一句话说明

本管线用于 PMC NXML 论文，通过 **NXML图文对提取 → 图文对基础过滤 → 图文对批量存储** 三步，生成“图片地址 + 图注 + 文内引用”的 Parquet 图文对数据集。

### 2.2 能解决什么问题

- 图注自动配对：解析 `<fig>` 下的 `<caption>`，与 `<graphic xlink:href>` 指向的图片配对。
- 文内引用挖掘：按 `xref rid` 精确匹配正文中引用该图的段落。
- 图片尺寸回填：从 ZIP 内图片读取真实宽高。
- 免图像处理：不复制、不转换图片，`graphic_ref` 只保留 ZIP 内相对路径。
- 按论文边界批量产出 Parquet。

### 2.3 不适用场景

- 论文不是 PMC NXML：Markdown 用 MD 管线，PDF 用 OCR 管线。
- 一个目录里没有 `.nxml` 或多个 `.nxml`：一个论文目录必须恰好一个 NXML。
- 图片不在 NXML 引用路径下：需要先调整目录结构。
- 需要 PDF 截图或图片格式转换：本管线不生成、不转换图像。

## 3. 输入数据说明

### 3.1 输入数据要求

| 项目 | 填写内容 |
| :--- | :--- |
| 输入形式 | 一个 ZIP 包 |
| ZIP 内容 | 一个或多个论文目录，每个目录内含一个 `.nxml` 与其引用的图片 |
| 必需内容 | 恰好一个 `.nxml`；NXML 中 `<graphic>` 引用的图片 |
| 图片路径 | 与 NXML 同目录，或 NXML 中 `xlink:href` 指向的相对路径 |
| 不需要 | `input.jsonl`、原 PDF、同名 GIF 副本、其他补充材料 |
| 图片格式 | JPG / PNG；GIF 仅在 JPG/PNG 缺失时兜底 |
| 数据量建议 | 先用 1 篇论文验证图注与引用，再批量 |

### 3.2 输入数据示例

```text
pmc_papers.zip
  paperA/
    paperA.nxml
    figure-001.jpg
    figure-002.jpg
    figure-003.jpg
```

说明：`paper_id` 优先取论文目录名；如果 NXML 直接在 ZIP 根目录，则取 NXML 文件名。

## 4. 输出数据说明

### 4.1 输出结果说明

| 项目 | 填写内容 |
| :--- | :--- |
| 输出形式 | 一个 ZIP 包 |
| 输出内容 | 一个或多个 Parquet 文件 |
| 输出格式 | Parquet，snappy 压缩 |
| 是否生成图像 | 否；只引用输入 ZIP 内图片 |
| 分批规则 | 按 `paper_id` 边界切分，单文件行数达到 `min_rows_per_file` 后另起文件 |

### 4.2 输出字段说明

| 字段 | 含义 | 类型 |
| :--- | :--- | :--- |
| `paper_id` | 论文 ID，取论文目录名或 NXML 文件名 | string |
| `pair_id` | 图文对 ID，形如 `<paper_id>_<图号>` | string |
| `graphic_ref` | 图片在输入 ZIP 内的相对路径 | string |
| `fig_caption` | 图注文本 | string |
| `img_width` | 图片宽度 | int |
| `img_height` | 图片高度 | int |
| `caption_tokens` | 图注单词数 | int |
| `inline_reference_num` | 引用该图的段落数 | int |
| `inline_references` | 引用段落列表（字符串化） | string |
| `subject` | 学科分类，ZIP 输入默认为空 | string |
| `batch_id` | Parquet 文件标识 | string |

### 4.3 输出示例

```json
{
  "paper_id": "paperA",
  "pair_id": "paperA_f001",
  "graphic_ref": "paperA/figure-001.jpg",
  "fig_caption": "Figure 1. ...",
  "img_width": 696,
  "img_height": 627,
  "caption_tokens": 28,
  "inline_reference_num": 1,
  "inline_references": "['...']",
  "subject": "",
  "batch_id": "part-0000"
}
```

## 5. 管线处理流程

### 5.1 流程概览

```text
【输入】ZIP（论文目录 + NXML + 图片）
        │
        ▼
① NXML图文对提取
   递归找 NXML → 解析 fig/caption/graphic → 匹配 xref 引用 → 读图片尺寸
        │
        ▼
② 图文对基础过滤
   按最小边长/纵横比/图注 token/引用段落数过滤
        │
        ▼
③ 图文对批量存储
   按 paper_id 边界切 Parquet，附加 batch_id，打包 ZIP
        │
        ▼
【输出】Parquet ZIP
```

### 5.2 算子列表

| 序号 | 算子名称 | 算子标签 | 是否必需 | 主要作用 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | NXML图文对提取 | 数据抽取 | 是 | 解析 NXML，抽取图片、图注、文内引用与图片尺寸。 |
| 2 | 图文对基础过滤 | 数据清洗 | 是 | 过滤小图、超宽图、无图注且无引用的图文对。 |
| 3 | 图文对批量存储 | 格式转换 | 是 | 按论文边界把记录写成 Parquet 并打包 ZIP。 |

## 6. 算子详细说明

### 6.1 NXML图文对提取（`PmcNxmlFigureTextExtractor`）

| 参数 | 类型 | 默认值 | 必填 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `input_zip` | ZIP 文件 | 无 | 是 | 包含论文目录、NXML 与图片的 ZIP |
| `output_jsonl` | JSONL 文件 | 无 | 是 | 每篇论文一行，包含 `figures` 与 `parquet_records` |

处理规则：

- 递归发现 ZIP 内全部 `.nxml`，每个 NXML 视为一篇论文。
- 解析 `<fig>` 的 `id`、`<label>`、`<caption>`，与 `<graphic xlink:href>` 配对。
- 图注中的 `<sup>/<sub>` 转成 `$^{...}$` / `$_{...}$`。
- 正文中按 `xref rid` 精确匹配引用段落。
- 图片宽高从 ZIP 内图片读取；读不到为 0，后续会被过滤。

### 6.2 图文对基础过滤（`ImageTextPairBaseFilter`）

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `min_image_edge` | 整数 | `200` | 图片宽、高下限 |
| `max_aspect_ratio` | 浮点 | `3` | 最大长宽比 |
| `min_caption_tokens` | 整数 | `10` | 图注单词数下限 |
| `min_inline_references` | 整数 | `1` | 引用段落数下限 |

保留规则：图注 token 数或引用段落数满足其一，且图片尺寸、纵横比同时满足。

### 6.3 图文对批量存储（`ImageTextPairBatchStore`）

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `input_jsonl` | JSONL 文件 | 无 | 过滤后的 JSONL |
| `output_zip` | ZIP 文件 | 无 | Parquet 输出 ZIP |
| `min_rows_per_file` | 整数 | `5000` | 单文件最少行数 |
| `file_prefix` | 字符串 | `part` | 文件名前缀与 `batch_id` 前缀 |

## 7. 文件约定

| 项目 | 当前版本 |
| :--- | :--- |
| 输入 | 一个 ZIP 包（论文目录 + NXML + 图片） |
| 图片 | ZIP 内相对路径 |
| 输出 | Parquet ZIP 包 |
| 账号密钥 | 不需要 |
| 学科分类 | ZIP 输入默认空，可传 `subject` |
