# MD论文图文对生产管线 说明文档

## 1. 流水线基本信息

| 项目 | 填写内容 |
| :--- | :--- |
| 流水线模板名称 | MD论文图文对生产管线 |
| 流水线模板类型 | 数据提取 |
| 适用场景 | 已转为 Markdown 的论文（含图片引用）批量加工，把“图片—图注—文内引用”整理成图文对数据。 |
| 输入数据类型 | 一个 ZIP 包，内含 `.md` 文件与图片，图片相对路径与 md 中的引用一致 |
| 输出数据类型 | Parquet（图文对记录表）ZIP 包 |

## 2. 管线简介

### 2.1 一句话说明

本管线用于 Markdown 论文，通过 **MD图文对提取 → 图文对基础过滤 → 图文对批量存储** 三步，生成“图片地址 + 图注 + 文内引用”的 Parquet 图文对数据集。

### 2.2 能解决什么问题

- 图注自动配对：取图片后一行优先、前一行兜底的非空行作为图注，并用图号正则校验。
- 文内引用挖掘：把正文重组成段落，按图号标签（Figure 1 / 图1 等）检索引用段落。
- 图片尺寸回填：从 ZIP 内图片读取真实宽高，写入 `img_width` / `img_height`。
- 免图像处理：不复制、不转换图片，`graphic_ref` 只保留 ZIP 内相对路径。
- 按论文边界批量产出 Parquet，并附加 `batch_id`。

### 2.3 不适用场景

- 论文不是 Markdown：PMC 用 NXML 管线，PDF 用 OCR 管线。
- 图片不在 md 的相对路径下：需要先调整目录结构或改写 md 中的图片路径。
- 图注不与图片相邻：当前配对只看图片前后一行。
- 需要 PDF 截图或图片格式转换：本管线不生成、不转换图像。

## 3. 输入数据说明

### 3.1 输入数据要求

| 项目 | 填写内容 |
| :--- | :--- |
| 输入形式 | 一个 ZIP 包 |
| ZIP 内容 | 一个或多个 `.md` 文件，以及 md 中引用的图片 |
| 图片路径 | 与 md 中的相对路径一致，例如 `figure/abc.jpeg` |
| 必需结构 | 每个 md 中的图片写法为 `![](相对路径)` |
| 可选内容 | 任意目录层级；算子会递归发现 `.md` |
| 不支持 | 图片集中在 ZIP 外、md 中写外部绝对地址 |
| 数据量建议 | 先用 1~2 篇论文验证图注配对与尺寸，再批量 |

### 3.2 输入数据示例

```text
md_papers.zip
  paperA.md
  figure/
    fig1.jpeg
    fig2.jpeg
```

md 中的引用示例：

```markdown
![](figure/fig1.jpeg)
Figure 1: Overall architecture of the model.
```

说明：`graphic_ref` 最终会写成 `figure/fig1.jpeg`，不写临时解压目录的绝对路径。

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
| `paper_id` | 论文 ID，取 md 文件名去后缀 | string |
| `pair_id` | 图文对 ID，形如 `<paper_id>_<序号>` | string |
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
  "pair_id": "paperA_0",
  "graphic_ref": "figure/fig1.jpeg",
  "fig_caption": "Figure 1: Overall architecture of the model.",
  "img_width": 640,
  "img_height": 480,
  "caption_tokens": 8,
  "inline_reference_num": 1,
  "inline_references": "['As shown in Figure 1, ...']",
  "subject": "",
  "batch_id": "part-0000"
}
```

## 5. 管线处理流程

### 5.1 流程概览

```text
【输入】ZIP（md + 图片）
        │
        ▼
① MD图文对提取
   递归找 md → 找图片 → 配前后一行图注 → 读图片尺寸 → 检索引用段落
        │
        ▼
② 图文对基础过滤
   按最小边长/纵横比/图注 token/引用段落数过滤，并同步裁剪 figures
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
| 1 | MD图文对提取 | 数据抽取 | 是 | 解析 Markdown，抽取图片、图注、文内引用与图片尺寸。 |
| 2 | 图文对基础过滤 | 数据清洗 | 是 | 过滤小图、超宽图、无图注且无引用的图文对。 |
| 3 | 图文对批量存储 | 格式转换 | 是 | 按论文边界把记录写成 Parquet 并打包 ZIP。 |

## 6. 算子详细说明

### 6.1 MD图文对提取（`MdFigureTextPairExtractor`）

| 参数 | 类型 | 默认值 | 必填 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `input_zip` | ZIP 文件 | 无 | 是 | 包含 md 与图片的 ZIP |
| `output_jsonl` | JSONL 文件 | 无 | 是 | 每篇论文一行，包含 `figures` 与 `parquet_records` |

处理规则：

- 递归发现 ZIP 内全部 `.md`，每个 md 视为一篇论文。
- 图注先看图片下一行，再看上一行，取第一个非空且能解析出图号的行。
- 正文按标题、列表、公式、表格等结构重组成段落，再按图号检索引用。
- 图片宽高从 ZIP 内图片实际读取；读不到为 0，后续会被过滤。
- `paper_id` 取 md 文件名去后缀；重名自动追加序号。

### 6.2 图文对基础过滤（`ImageTextPairBaseFilter`）

| 参数 | 类型 | 默认值 | 必填 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `input_jsonl` | JSONL 文件 | 无 | 是 | 第 1 步输出 |
| `output_jsonl` | JSONL 文件 | 无 | 是 | 过滤后输出 |
| `min_image_edge` | 整数 | `200` | 否 | 图片宽、高都不得小于该值 |
| `max_aspect_ratio` | 浮点 | `3` | 否 | 允许的最大长宽比 |
| `min_caption_tokens` | 整数 | `10` | 否 | 图注单词数下限 |
| `min_inline_references` | 整数 | `1` | 否 | 引用段落数下限 |

保留规则：图注 token 数或引用段落数满足其一，且图片尺寸、纵横比同时满足。被删除的图会同步从 `figures` 中移除。

### 6.3 图文对批量存储（`ImageTextPairBatchStore`）

| 参数 | 类型 | 默认值 | 必填 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `input_jsonl` | JSONL 文件 | 无 | 是 | 第 2 步输出 |
| `output_zip` | ZIP 文件 | 无 | 是 | Parquet 输出 ZIP |
| `min_rows_per_file` | 整数 | `5000` | 否 | 单文件最少行数，按 `paper_id` 边界切分 |
| `file_prefix` | 字符串 | `part` | 否 | 产物文件名前缀，同时作为 `batch_id` 前缀 |

说明：`processing_success=false` 的论文默认跳过；该算子会自动识别 `page_text` / `formula_latex` / 普通图文对三种 schema，本管线使用普通图文对 schema。

## 7. 文件约定

| 项目 | 当前版本 |
| :--- | :--- |
| 输入 | 一个 ZIP 包（md + 图片） |
| 图片 | ZIP 内相对路径 |
| 输出 | Parquet ZIP 包 |
| 账号密钥 | 不需要 |
| 单算子快捷版 | `MdFigureTextPairBuilder`（`input_zip` → `output_zip`） |
