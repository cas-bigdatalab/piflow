---
name: TextLengthFilter
description: "按字符长度过滤文本样本，保留长度在 [min_len, max_len] 区间内的记录；输入支持 json 数组与 jsonl，输出格式由扩展名决定。当用户需要按文本总长度筛除过短或过长样本时使用此 skill。"
name_zh: "按文本长度过滤"
version: 1.0.0
tag: "过滤与筛选"
input_params:
  - name: input_path
    name_zh: "输入数据文件路径"
    role: input_data
    type: file
    required: true
    description: "输入数据文件路径，支持 .json（记录数组）与 .jsonl"
  - name: output_path
    name_zh: "输出数据文件路径"
    role: output_data
    type: file
    required: true
    description: "输出数据文件路径，扩展名 .json 或 .jsonl 决定输出格式"
  - name: min_len
    name_zh: "最小字符数"
    role: data
    type: integer
    required: false
    default: 0
    description: "保留样本的最小字符长度（含），默认 0"
  - name: max_len
    name_zh: "最大字符数"
    role: data
    type: integer
    required: false
    default: 2147483647
    description: "保留样本的最大字符长度（含），默认不限制"
  - name: text_key
    name_zh: "文本字段名"
    role: data
    type: string
    required: false
    default: text
    description: "记录中的文本字段名，默认 text"
output_params:
  - name: output_path
    name_zh: "过滤结果文件"
    role: output_data
    type: file
    description: "保留的样本，格式与输出扩展名一致"
---

# Text Length Filter 技能

## 功能说明

按字符长度过滤文本样本，保留长度在 [min_len, max_len] 区间内的记录；输入支持 json 数组与 jsonl，输出格式由扩展名决定。当用户需要按文本总长度筛除过短或过长样本时使用此 skill。

## 触发条件

- DAG 类型：过滤与筛选
- 当用户提到“文本长度过滤”时优先考虑使用此技能。
- 当用户提到“按长度过滤”时优先考虑使用此技能。
- 当用户提到“text_length_filter”时优先考虑使用此技能。
- 当用户提到“文本总长度筛选”时优先考虑使用此技能。

## 核心功能

- 按字符长度区间过滤，min_len 与 max_len 均为闭区间
- 输入自动识别 json 数组与 jsonl
- 输出格式跟随扩展名，json 写数组、jsonl 逐行写
- 支持自定义文本字段名

## 处理逻辑

- 读取输入记录，逐条取 text_key 字段
- 保留 min_len <= len(text) <= max_len 的记录
- 字段缺失或非字符串的记录直接跳过
- 按输出扩展名写回 json 或 jsonl

## 支持的文件格式

- JSON
- JSONL

## 使用方法

```bash
python scripts/run_text_length_filter.py --input_path <input_path> --output_path <output_path> [--min_len <min_len>] [--max_len <max_len>] [--text_key <text_key>]
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_path | file | 是 | - | 输入数据文件路径，支持 .json（记录数组）与 .jsonl |
| output_path | file | 是 | - | 输出数据文件路径，扩展名 .json 或 .jsonl 决定输出格式 |
| min_len | integer | 否 | 0 | 保留样本的最小字符长度（含），默认 0 |
| max_len | integer | 否 | 2147483647 | 保留样本的最大字符长度（含），默认不限制 |
| text_key | string | 否 | text | 记录中的文本字段名，默认 text |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_path | file | - | 保留的样本，格式与输出扩展名一致 |

## 示例

### 过滤过短文本

```bash
python scripts/run_text_length_filter.py --input_path input.json --output_path output.jsonl --min_len 30
```

## 输出结构

output.jsonl（或 output.json）
  保留的原始记录，字段不变

## 依赖

- Python 3.x
- 标准库 json/os

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
