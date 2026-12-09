# PDF截图管线 说明文档

## 1. 流水线基本信息

| 项目 | 填写内容 |
| :--- | :--- |
| 流水线模板名称 | PDF截图管线 |
| 流水线模板类型 | 数据提取 |
| 适用场景 | 已有截图参数列表（记录 PDF 路径与每张图的 bbox）时，按 bbox 从 PDF 原页裁切图像并保存；典型用于补裁图、换参数重裁。 |
| 输入数据类型 | PDF 文件 + 截图参数 JSONL |
| 输出数据类型 | JPEG 图像 ZIP 包 |

## 2. 管线简介

### 2.1 一句话说明

本管线只含一个算子，用于读取 PDF 与截图参数 JSONL，按 OCR 页宽高计算渲染倍率，按 bbox 裁切并输出 JPEG，最终打包为 ZIP。

### 2.2 能解决什么问题

- 补图：已有 bbox 但还没有裁好的图像。
- 重裁：调整 `padding` 后重新裁切，不需要重跑 OCR。
- 批量：一个 JSONL 可包含多页、多张图，统一输出一个图片 ZIP。
- 适配 OCR 抽取算子：可直接读取 OCR 页面/公式提取结果里的 `figures` 字符串。

### 2.3 不适用场景

- 没有截图参数：本管线不从 PDF 里自动发现图片，必须提供 bbox。
- 源文件不是 PDF：`pdf_path` 不存在或不是 `.pdf` 时直接失败。
- 需要 Parquet 记录：本管线只产出图片 ZIP，不产出数据集行。
- 需要对象存储直读直写：当前版本只处理文件。

## 3. 输入数据说明

### 3.1 输入数据要求

| 项目 | 填写内容 |
| :--- | :--- |
| 输入数据 | 一个PDF 文件 + 一个截图参数 JSONL |
| PDF 要求 | 路径真实存在，扩展名为 `.pdf` |
| JSONL 行数 | 1 行或多行；每行可包含多页、多张图 |
| 必需字段 | `pages[].page_index`、`pages[].width`、`pages[].height`、`pages[].images[].graphic_ref`、`pages[].images[].bbox` |
| 可选写法 | 也可直接给 `figures` 字符串（OCR页面/公式提取算子的输出），内部包含 `pdf_path` 与 `pages[]` |
| bbox 格式 | `[左, 上, 右, 下]`，OCR 像素坐标 |
| 输出命名 | `graphic_ref` 的文件名部分；重名自动追加 `_2`、`_3` |

### 3.2 输入数据示例

```json
{
  "pages": [
    {
      "page_index": 1,
      "width": 2382,
      "height": 3118,
      "images": [
        {"graphic_ref": "p1_fig1.jpg", "bbox": [160, 360, 1240, 1520]},
        {"graphic_ref": "oss://demo-bucket/sci_image/p1_fig2.jpg", "bbox": [1220, 400, 2240, 1240]}
      ]
    }
  ]
}
```

说明：`graphic_ref` 可以是纯文件名、相对路径或带 `oss://` 前缀的路径；本管线只取文件名作为 ZIP 内文件名。

## 4. 输出数据说明

### 4.1 输出结果说明

| 项目 | 填写内容 |
| :--- | :--- |
| 输出形式 | 一个 ZIP 包 |
| 输出内容 | 按 bbox 裁切好的 JPEG 图像 |
| 输出格式 | JPEG，RGB，quality=100 |
| 是否产出记录 | 否；只产出图像文件 |
| 文件命名 | 取 `graphic_ref` 的文件名；重名追加序号 |

### 4.2 输出示例

```text
output_crops.zip
  page0_full.jpg
  p1_fig1.jpg
  p1_fig2.jpg
  p1_fig1_2.jpg
  p3_clip.jpg
```

## 5. 管线处理流程

### 5.1 流程概览

```text
【输入】PDF + 截图参数 JSONL
        │
        ▼
读取 JSONL（pages 或 figures）
        │
        ▼
按 OCR 页宽高 / PDF 页宽高计算渲染倍率
        │
        ▼
按 bbox 外扩 padding，限制在页面内
        │
        ▼
渲染页面 → 裁切 → JPEG（RGB, quality=100）
        │
        ▼
写入 output_zip
        │
        ▼
【输出】JPEG 图像 ZIP
```

### 5.2 算子列表

| 序号 | 算子名称 | 算子标签 | 是否必需 | 主要作用 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | 图文对PDF截图 | 数据抽取 | 是 | 按截图参数从 PDF 原页裁切 JPEG 并打包 ZIP。 |

## 6. 算子详细说明

### 6.1 图文对PDF截图（`PdfBboxCropper`）

#### 基本信息

| 项目 | 内容 |
| :--- | :--- |
| 算子名称 | 图文对PDF截图 |
| 英文名 | `PdfBboxCropper` |
| 标签 | 数据抽取 |
| 输入 | `pdf_path`、`input_jsonl`、`padding` |
| 输出 | `output_zip` |

#### 参数说明

| 参数 | 类型 | 默认值 | 必填 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `pdf_path` | 文件路径 | 无 | 是 | PDF 文件路径，必须以 `.pdf` 结尾 |
| `input_jsonl` | JSONL 文件 | 无 | 是 | 截图参数列表，支持 `pages` 或 `figures` |
| `output_zip` | ZIP 路径 | 无 | 是 | 输出图片 ZIP |
| `padding` | 整数 | `0` | 否 | 裁切框四周外扩像素数 |

#### 处理规则

- 渲染倍率：`OCR 页宽 / PDF 页宽`、`OCR 页高 / PDF 页高`，保证 bbox 与渲染图对齐。
- 裁切坐标：left/top 向下取整，right/bottom 向上取整，再外扩 `padding`。
- 越界处理：裁切框会限制在页面范围内。
- 文件名：取 `graphic_ref` 的文件名；同名自动加 `_2`、`_3`。
- 跳过：`page_index` 越界、bbox 非法时记录错误，不影响其他图。

#### 输入/输出示例

输入见 3.2；输出见 4.2。

## 7. 文件约定

| 项目 | 当前版本 |
| :--- | :--- |
| PDF 来源 | 文件输入 |
| 图像存储 | ZIP 包 |
| 账号密钥 | 不需要 |
| 记录输出 | 无记录 |
| 截图参数 | JSONL 或 `figures` 字符串 |
