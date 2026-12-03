---
name: PdfBboxCropper
description: "使用用户传入的 PDF 文件，按截图参数列表（JSONL）中的页码与 bbox 渲染并裁切图像，最终打包为 ZIP。当用户需要根据 PDF 与 bbox 批量截图、为图文对补图或按新参数重裁图时使用此 skill。"
name_zh: "图文对PDF截图"
version: 1.0.0
tag: "数据抽取"
input_params:
  - name: pdf_path
    name_zh: "PDF文件路径"
    role: input_data
    type: string
    required: true
    description: "需要截图的原 PDF 文件路径，通常由上游 source_stop 算子传入"
  - name: input_jsonl
    name_zh: "截图参数列表JSONL路径"
    role: input_data
    type: jsonl_file
    required: true
    description: "输入截图参数列表 JSONL 路径，每行包含 pages[].images[].bbox"
  - name: output_zip
    name_zh: "输出截图压缩包路径"
    role: output_data
    type: file
    required: true
    description: "裁切后 JPEG 图像打包的 ZIP 路径"
  - name: padding
    name_zh: "图像边缘填充白边"
    role: data
    type: integer
    required: false
    default: 0
    description: "裁切框四周向外扩展的像素数，默认 0"
output_params:
  - name: output_zip
    name_zh: "截图压缩包"
    role: output_data
    type: file
    description: "包含所有裁切 JPEG 的 ZIP 压缩包"
publisher: COMMUNITY
---

# PDF BBox Cropper 技能

## 功能说明

使用用户传入的 PDF 文件，按截图参数列表（JSONL）中的页码与 bbox 从 PDF 原页渲染并裁切图像，最终打包为 ZIP。当用户需要根据 PDF 与 bbox 批量截图、为图文对补图或按新参数重裁图时使用此 skill。

## 触发条件

- DAG 类型：数据抽取
- 当用户提到“PDF按bbox截图”时优先考虑使用此技能。
- 当用户提到“图文对补图”时优先考虑使用此技能。
- 当用户提到“PDF批量裁图”时优先考虑使用此技能。

## 核心功能

- 读取用户传入的 PDF 文件，逐行读取截图参数列表中的 pages 与 bbox
- 按 OCR 页宽高与 PDF 页宽高计算渲染倍率，保证 bbox 与渲染图像对齐
- 按每张图的 bbox 裁切，支持四周外扩 padding 并自动限制在页面范围内
- 图像统一编码为 JPEG（RGB，quality=100），按 graphic_ref 文件名写入 ZIP
- 文件缺失、非法 bbox、页码越界等异常逐条记录并跳过，不影响其余记录

## 处理逻辑

- 使用输入参数 pdf_path 打开 PDF 文件，校验存在性与 .pdf 后缀
- 读取 JSONL，解析 pages[].page_index/width/height、images[].graphic_ref/bbox
- 按 page_index 取页，按 Matrix(OCR页宽/PDF页宽, OCR页高/PDF页高) 渲染页面
- bbox 左/上向下取整、右/下向上取整，再外扩 padding 像素并限制在图像范围内
- 裁切后保存为 JPEG（quality=100），文件名取 graphic_ref 的文件名部分，重名自动追加序号
- 全部图像写入 output_zip，任务结束时输出包含处理统计的 JSON 摘要

## 支持的文件格式

- JSONL（截图参数列表）
- PDF（输入文档）
- ZIP（内含 JPEG 图像）

## 使用方法

```bash
python scripts/run_pdf_bbox_cropper.py --pdf_path <pdf_path> --input_jsonl <input_jsonl> --output_zip <output_zip> [--padding <padding>]
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| pdf_path | string | 是 | - | 需要截图的原 PDF 文件路径，通常由上游 source_stop 算子传入 |
| input_jsonl | jsonl_file | 是 | - | 输入截图参数列表 JSONL 路径，每行包含 pages[].images[].bbox |
| output_zip | file | 是 | - | 裁切后 JPEG 图像打包的 ZIP 路径 |
| padding | integer | 否 | 0 | 裁切框四周向外扩展的像素数，默认 0 |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_zip | file | - | 包含所有裁切 JPEG 的 ZIP 压缩包 |

## 示例

### 基本调用

```bash
python scripts/run_pdf_bbox_cropper.py --pdf_path paper.pdf --input_jsonl image_crop.jsonl --output_zip crops.zip --padding 2
```

## 输出结构

output.zip
├── page0_full.jpg
├── p1_fig1.jpg
└── p1_fig2.jpg

## 依赖

- Python 3.x
- pymupdf
- Pillow

## 安装依赖

```bash
pip install pymupdf Pillow
```

## 注意事项

- 所有中文内容按 UTF-8 处理。
- JSONL 中不再需要 pdf_path 字段，PDF 文件统一由 pdf_path 参数传入。
- pdf_path 只支持本地文件路径；文件不存在或不是 .pdf 时任务直接失败。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
