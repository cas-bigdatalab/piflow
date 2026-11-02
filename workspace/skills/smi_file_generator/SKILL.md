---
name: smi_file_generator
description: "读取化学分子式中间 JSON 结果文件，按其中记录的化学式部分（SMILES 与物质名称）生成标准 .smi 文件，每行一条 \"<SMILES> <IUPAC_Name>\" 记录。当用户需要把化学式中间结果写入 .smi 文件时使用此技能。"
name_zh: "SMILE文件生成器"
version: 1.0.0
tag: "数据转换"
input_params:
  - name: input_path
    name_zh: "中间JSON文件路径"
    role: input_data
    type: string
    required: true
    description: "化学分子式中间 JSON 文件路径，即 chemical_formula_extractor 的输出文件"
  - name: output_path
    name_zh: "smi文件输出路径"
    role: output_data
    type: string
    required: true
    description: "smi 文件输出路径（带文件名和扩展名）；若不以 .smi 结尾则视为目录，自动追加 <名称>.smi"
output_params:
  - name: output_path
    name_zh: "smi文件输出路径"
    role: output_data
    type: smi_file
    description: "生成的 .smi 文件路径，内容为 <SMILES> <IUPAC_Name> 逐行记录"
---

# SMI File Generator 技能

## 功能说明

本技能只负责“生成”这一段：读取中间 JSON，按化学式部分逐行写出 .smi 文件。数据集文件的原位提取由 chemical_formula_extractor 技能完成。

## 触发条件

- DAG 类型：数据转换
- 当用户提到“生成smi文件”时优先考虑使用此技能。
- 当用户提到“JSON转smi”时优先考虑使用此技能。
- 当用户提到“化学式写为smi”时优先考虑使用此技能。
- 当用户需要把 chemical_formula_extractor 产出的中间 JSON 转成 .smi 文件时使用。
- 当用户已经持有包含 SMILES 与物质名称的 JSON 结果，并需要标准 .smi 文本时使用。
- 当用户直接要求“提取并生成 smi 文件”时，先调用 chemical_formula_extractor 得到中间 JSON，再调用本技能。

## 核心功能

- 读取中间 JSON 的 records 列表，逐条取 SMILES 与物质名称
- 兼容大小写不同的字段名（smiles/SMILES、IUPAC_Name/name 等），缺失名称时回退到顶层 IUPAC_Name
- 按 output_path 生成 .smi 文件，文件名默认取物质名称；未提供目标名称时回退输入文件名
- smi 文件内容格式为 <SMILES> <IUPAC_Name>，每行一条记录，UTF-8 编码
- 无有效 SMILES 记录时仍写出空 .smi 文件并给出 warning，保证输出路径可观测

## 处理逻辑

- 读取 input_path 指向的中间 JSON 文件（UTF-8）。
- 解析 records 列表；兼容顶层直接携带 smiles 的单条记录或记录数组。
- 逐条提取 SMILES 与物质名称，忽略缺少 SMILES 的记录。
- 若 output_path 以 .smi 结尾，直接作为输出文件路径；否则视为目录，追加 <名称>.smi 作为文件名。
- 按 '<SMILES> <IUPAC_Name>' 格式逐行写入 .smi 文件（UTF-8 编码）。
- 向标准输出打印 JSON 摘要，包含 status、output_path、record_count。

## 支持的文件格式

- json

## 使用方法

```bash
python scripts/run_smi_file_generator.py --input_path <input_path> --output_path <output_path>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_path | string | 是 | - | 化学分子式中间 JSON 文件路径，即 chemical_formula_extractor 的输出文件 |
| output_path | string | 是 | - | smi 文件输出路径（带文件名和扩展名）；若不以 .smi 结尾则视为目录，自动追加 <名称>.smi |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_path | smi_file | - | 生成的 .smi 文件路径，内容为 <SMILES> <IUPAC_Name> 逐行记录 |

## 示例

### 从中间 JSON 生成 smi 文件

```bash
python scripts/run_smi_file_generator.py --input_path temp/output/formula.json --output_path temp/output/acetic_acid.smi
```

### 默认文件名输出（output_path 为目录）

```bash
python scripts/run_smi_file_generator.py --input_path temp/output/formula.json --output_path temp/output
```

## 输出格式

.smi 文本文件，UTF-8 编码，每行一条 '<SMILES> <IUPAC_Name>' 记录；无记录时写出空文件并通过 warning 说明。

## 输出示例

```json
[
  "CC(O)=O acetic_acid"
]
```

## 依赖

- Python 3.x

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
- 输入必须是 chemical_formula_extractor 产出的中间 JSON；直接给 xlsx/csv 数据集时先调用提取技能。
- 图标策略：未提供 assets/icon.png，兜底使用分类图标（数据转换 → simple-data-format.png）。
