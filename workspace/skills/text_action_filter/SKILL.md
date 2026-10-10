---
name: text_action_filter
description: |
  文本动作词过滤器。过滤以保留文本中包含操作的文本。
  本SKILL使用依赖data_juicer，请在调用前安装好python环境并安装data_juicer，你可用以下指令进行安装：
  pip install py-data-juicer
  
  当用户提到动作词过滤、动词检测、文本动作过滤、文本操作词过滤等需求时使用此skill。

name_zh: 文本动作词过滤器算子
input_params:
  - name: input_path
    name_zh: 输入数据文件路径 (JSON/JSONL格式)
    role: input_data
    type: string
    required: true
    description: 输入数据文件路径 (JSON/JSONL格式)

  - name: output_path
    name_zh: 输出数据文件路径 (JSONL格式)
    role: output_data
    type: string
    required: true
    description: 输出数据文件路径 (JSONL格式)

  - name: lang
    name_zh: 语言代码
    role: data
    type: string
    required: false
    default: en
    description: 语言代码（en 或 zh）

  - name: min_action_num
    name_zh: 最小动作词数量
    role: data
    type: int
    required: false
    default: 1
    description: 最小动作词数量

  - name: num_proc
    name_zh: 并行处理的进程数
    role: data
    type: int
    required: false
    default: 1
    description: 并行处理的进程数
  - name: text_key
    name_zh: 要操作的文本字段名
    role: data
    type: string
    required: false
    default: text
    description: 要操作的文本字段名


output_params:
  - name: output_path
    name_zh: 过滤后的JSONL格式数据文件
    role: output_data
    type: jsonl_file
    description: 过滤后的JSONL格式数据文件
tag: 数据筛选
publisher: COMMUNITY
---

## 功能概述

该算子使用 spaCy 模型检测文本中的动作词（动词），过滤保留动作词数量大于指定最小值的样本。

## 核心参数

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_path | string | 是 | - | 输入数据文件路径 (JSON/JSONL格式) |
| output_path | string | 是 | - | 输出数据文件路径 (JSONL格式) |
| lang | string | 否 | 'en' | 语言代码：'en' 或 'zh' |
| min_action_num | int | 否 | 1 | 最小动作词数量 |
| num_proc | int | 否 | 1 | 并行处理的进程数 |
| text_key | string | 否 | text | 要操作的文本字段名 |

## 输入数据格式

输入文件应为 JSON 或 JSONL 格式，每行包含一个样本，样本需包含 `text_key` 指定的字段（默认 `text`）：

```json
{"<text_key>": "Tom is playing piano."}
```

## 输出数据格式

输出为 JSONL 格式，每行一个符合条件的样本。

## 使用示例

### 命令行调用

```bash
# 英语动作词过滤
python scripts/run_text_action_filter.py \
  --input_path /path/to/input.jsonl \
  --output_path /path/to/output.jsonl \
  --lang en \
  --min_action_num 1

# 中文动作词过滤
python scripts/run_text_action_filter.py \
  --input_path /path/to/input.jsonl \
  --output_path /path/to/output.jsonl \
  --lang zh \
  --min_action_num 1
```

### 参数说明

- `--input_path`: 输入文件路径
- `--output_path`: 输出文件路径  
- `--lang`: 语言代码（默认 en，仅支持 en 和 zh）
- `--min_action_num`: 最小动作词数量（默认1）
- `--num_proc`: 并行进程数，默认1
- `--text_key`: 要操作的文本字段名（默认text）

## 注意事项

1. 该算子使用 spaCy 模型进行动作词检测
2. 需要安装 spacy-pkuseg（pip install spacy-pkuseg）
3. 仅支持英语(en)和中文(zh)