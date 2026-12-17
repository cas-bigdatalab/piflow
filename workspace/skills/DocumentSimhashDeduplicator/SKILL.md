---
name: DocumentSimhashDeduplicator
description: "使用 64 位 SimHash 在文档级别做近似去重：按 space/character 分词、shingle 窗口加权、分块索引与汉明距离判定，保留首次出现的样本。输入支持 json 数组与 jsonl。当用户需要对整篇文本做近重复去重时使用此 skill。"
name_zh: "文档SimHash去重"
version: 1.0.0
tag: "去重"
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
    description: "去重后数据文件路径，扩展名 .json 或 .jsonl 决定输出格式"
  - name: tokenization
    name_zh: "分词方式"
    role: data
    type: string
    required: false
    default: space
    description: "space 按空白分词，character 按字符切分"
  - name: window_size
    name_zh: "shingle窗口大小"
    role: data
    type: integer
    required: false
    default: 3
    description: "构造 n-gram shingle 的窗口大小，默认 3"
  - name: lowercase
    name_zh: "是否转小写"
    role: data
    type: boolean
    required: false
    default: true
    description: "计算指纹前是否统一转小写，默认 true"
  - name: ignore_pattern
    name_zh: "忽略字符模式"
    role: data
    type: string
    required: false
    default: "\\p{P}"
    description: "计算指纹前剔除的字符，\\p{P} 表示全部 Unicode 标点"
  - name: num_blocks
    name_zh: "分块数"
    role: data
    type: integer
    required: false
    default: 6
    description: "64 位指纹的分块数量，用于候选检索，默认 6"
  - name: hamming_distance
    name_zh: "汉明距离阈值"
    role: data
    type: integer
    required: false
    default: 4
    description: "指纹汉明距离不超过该值判定为重复，默认 4"
  - name: text_key
    name_zh: "文本字段名"
    role: data
    type: string
    required: false
    default: text
    description: "记录中的文本字段名，默认 text"
output_params:
  - name: output_path
    name_zh: "去重结果文件"
    role: output_data
    type: file
    description: "去重后保留的样本，字段与输入一致"
---

# Document SimHash Deduplicator 技能

## 功能说明

使用 64 位 SimHash 在文档级别做近似去重：按 space/character 分词、shingle 窗口加权、分块索引与汉明距离判定，保留首次出现的样本。输入支持 json 数组与 jsonl。当用户需要对整篇文本做近重复去重时使用此 skill。

## 触发条件

- DAG 类型：去重
- 当用户提到“SimHash去重”时优先考虑使用此技能。
- 当用户提到“文档近似去重”时优先考虑使用此技能。
- 当用户提到“近重复文档去重”时优先考虑使用此技能。
- 当用户提到“document_simhash_deduplicator”时优先考虑使用此技能。

## 核心功能

- 64 位 SimHash 指纹，纯标准库实现，无额外依赖
- 支持 space 与 character 两种分词方式
- shingle 窗口构造 n-gram 特征
- 按 num_blocks 分块建索引，只在候选集合内比较汉明距离
- 支持大小写归一与标点剔除（\p{P}）
- 保留首次出现的样本，输出字段与输入一致

## 处理逻辑

- 逐条读取记录，按配置归一化文本并切词
- 构造 window_size 的 shingle 并计算 64 位 SimHash
- 把指纹按 num_blocks 分块写入索引
- 新样本与同块候选比较汉明距离，超过阈值则保留并登记
- 按输出扩展名写回 json 或 jsonl

## 支持的文件格式

- JSON
- JSONL

## 使用方法

```bash
python scripts/run_document_simhash_deduplicator.py --input_path <input_path> --output_path <output_path> [--tokenization <tokenization>] [--window_size <window_size>] [--lowercase <lowercase>] [--ignore_pattern <ignore_pattern>] [--num_blocks <num_blocks>] [--hamming_distance <hamming_distance>] [--text_key <text_key>]
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_path | file | 是 | - | 输入数据文件路径，支持 .json（记录数组）与 .jsonl |
| output_path | file | 是 | - | 去重后数据文件路径，扩展名 .json 或 .jsonl 决定输出格式 |
| tokenization | string | 否 | space | space 按空白分词，character 按字符切分 |
| window_size | integer | 否 | 3 | 构造 n-gram shingle 的窗口大小，默认 3 |
| lowercase | boolean | 否 | True | 计算指纹前是否统一转小写，默认 true |
| ignore_pattern | string | 否 | \p{P} | 计算指纹前剔除的字符，\p{P} 表示全部 Unicode 标点 |
| num_blocks | integer | 否 | 6 | 64 位指纹的分块数量，用于候选检索，默认 6 |
| hamming_distance | integer | 否 | 4 | 指纹汉明距离不超过该值判定为重复，默认 4 |
| text_key | string | 否 | text | 记录中的文本字段名，默认 text |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_path | file | - | 去重后保留的样本，字段与输入一致 |

## 示例

### 英文指令语料近重复去重

```bash
python scripts/run_document_simhash_deduplicator.py --input_path input.json --output_path output.jsonl --tokenization space --window_size 3 --num_blocks 9 --hamming_distance 7
```

## 输出结构

output.jsonl（或 output.json）
  去重后保留的原始记录

## 依赖

- Python 3.x
- 标准库 hashlib/json/re/unicodedata

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
