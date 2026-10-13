---
name: smi_generator
description: "从包含化学分子式信息的 xlsx 或 csv 文件中，根据指定的 IUPAC_Name 名称匹配 IUPAC_Name 列，提取 SMILES 与 IUPAC_Name 数据并生成 .smi 文件。当用户需要从化学分子式表格中提取指定物质的 SMILES 并输出为 smi 文件时使用此技能。"
name_zh: SMILE文件生成器
version: 1.0.0
tag: "数据转换"
input_params:
  - name: input_path
    name_zh: 输入文件路径
    role: input_data
    type: string
    required: true
    description: "输入文件路径，支持 xlsx/xls/csv 文件（csv 注意编码）"
  - name: IUPAC_Name
    name_zh: 目标化学物质IUPAC名称
    role: data
    type: string
    required: true
    description: "目标化学物质 IUPAC 名称，用于匹配输入文件中的 IUPAC_Name 列"
  - name: output_path
    name_zh: smi文件输出路径
    role: output_data
    type: string
    required: true
    description: "smi 文件输出路径（带文件名和扩展名）；若不以 .smi 结尾则视为目录，自动追加 <IUPAC_Name>.smi"
output_params:
  - name: output_path
    name_zh: smi文件输出路径
    role: output_data
    type: smi_file
    description: "生成的 .smi 文件路径，内容为 <SMILES> <IUPAC_Name> 逐行记录"
disciplinary_field: 化工
---

# SMI Generator 技能

## 功能说明

从包含化学分子式信息的 xlsx 或 csv 文件中，根据指定的 IUPAC_Name 名称匹配 IUPAC_Name 列，提取 SMILES 与 IUPAC_Name 数据并生成 .smi 文件。当用户需要从化学分子式表格中提取指定物质的 SMILES 并输出为 smi 文件时使用此技能。

## 触发条件

- DAG 类型：数据转换
- 当用户提到“提取SMILES”时优先考虑使用此技能。
- 当用户提到“生成smi文件”时优先考虑使用此技能。
- 当用户提到“xlsx转smi”时优先考虑使用此技能。
- 当用户明确要求从 xlsx/csv 化学分子式文件提取指定物质的 SMILES 时使用。
- 当用户需要根据 IUPAC_Name 名称生成 .smi 文件时使用。

## 核心功能

- 支持读取 xlsx 与 csv 文件（csv 自动尝试 utf-8-sig/utf-8/gbk/gb18030/latin-1 编码）
- 基于 IUPAC_Name 列精确匹配目标物质名称，匹配失败时回退大小写不敏感匹配
- 按 output_path 生成 .smi 文件，文件名默认为 <IUPAC_Name>.smi
- smi 文件内容格式为 <SMILES> <IUPAC_Name>，每行一条匹配记录

## 处理逻辑

- 读取 input_path 指向的 xlsx 或 csv 文件，首行作为表头。
- 在表头中定位 SMILES 列与 IUPAC_Name 列（支持精确、大小写不敏感与包含匹配）。
- 筛选 IUPAC_Name 列等于传入 IUPAC_Name 的记录；若无精确匹配，回退大小写不敏感匹配。
- 若 output_path 以 .smi 结尾，直接作为输出文件路径；否则视为目录，追加 <IUPAC_Name>.smi 作为文件名。
- 将匹配记录按 '<SMILES> <IUPAC_Name>' 格式逐行写入 .smi 文件（UTF-8 编码）。
- 输出 JSON 摘要包含 status、output_path、matched_count、IUPAC_Name。

## 支持的文件格式

- xlsx
- xls
- csv

## 使用方法

```bash
python scripts/run_smi_generator.py --input_path <input_path> --IUPAC_Name <IUPAC_Name> --output_path <output_path>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_path | string | 是 | - | 输入文件路径，支持 xlsx/xls/csv 文件（csv 注意编码） |
| IUPAC_Name | string | 是 | - | 目标化学物质 IUPAC 名称，用于匹配输入文件中的 IUPAC_Name 列 |
| output_path | string | 是 | - | smi 文件输出路径（带文件名和扩展名）；若不以 .smi 结尾则视为目录，自动追加 <IUPAC_Name>.smi |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_path | text_file | - | 生成的 .smi 文件路径，内容为 <SMILES> <IUPAC_Name> 逐行记录 |

## 示例

### 从 xlsx 提取指定物质的 SMILES

```bash
python scripts/run_smi_generator.py --input_path temp/CHEM-CORPUS-F068.xlsx --IUPAC_Name "(5-(3,5-dichlorobenzyl)-4-isopropyl-1-methyl-1H-imidazol-2-yl)methanamine" --output_path temp/output/acetic_acid.smi
```

### 默认文件名输出（output_path 为目录）

```bash
python scripts/run_smi_generator.py --input_path temp/CHEM-CORPUS-F068.xlsx --IUPAC_Name acetic_acid --output_path temp/output
```

## 输出示例

```json
[
  "CC(O)=O acetic_acid"
]
```

## 依赖

- Python 3.x
- openpyxl (读取 xlsx 文件需要)

## 注意事项

- 所有中文内容按 UTF-8 处理。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
