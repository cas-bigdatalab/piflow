---
name: chemical_formula_extractor
description: "从包含化学分子式信息的 xlsx、xls 或 csv 数据集中，按指定的 IUPAC_Name 匹配记录，提取化学分子式（SMILES 与 IUPAC_Name）并输出为中间 JSON 结果文件，供后续生成 .smi 文件的技能直接复用。当用户需要从化学数据集文件中提取指定物质的化学式中间结果时使用此技能。"
name_zh: "化学分子式提取器"
version: 1.0.0
tag: "数据转换"
input_params:
  - name: input_path
    name_zh: "数据集文件路径"
    role: input_data
    type: string
    required: true
    description: "数据集文件路径，支持 xlsx/xls/csv 文件（csv 注意编码）"
  - name: IUPAC_Name
    name_zh: "目标化学物质IUPAC名称"
    role: data
    type: string
    required: true
    description: "目标化学物质 IUPAC 名称，用于匹配数据集中的 IUPAC_Name 列"
  - name: output_path
    name_zh: "中间JSON输出路径"
    role: output_data
    type: string
    required: true
    description: "中间 JSON 输出路径（带文件名和扩展名）；若不以 .json 结尾则视为目录，自动追加 <IUPAC_Name>.json"
output_params:
  - name: output_path
    name_zh: "中间JSON结果文件路径"
    role: output_data
    type: json_file
    description: "生成的中间 JSON 文件路径，包含 records 列表（每项含 name 与 smiles）"
---

# Chemical Formula Extractor 技能

## 功能说明

本技能只负责“提取”这一段：读取数据集文件，按 IUPAC_Name 定位目标物质，把化学分子式信息整理成结构化的中间 JSON 文件。生成 .smi 文件由 smi_file_generator 技能完成。

## 触发条件

- DAG 类型：数据转换
- 当用户提到“提取化学分子式”时优先考虑使用此技能。
- 当用户提到“提取SMILES中间结果”时优先考虑使用此技能。
- 当用户提到“化学式提取为JSON”时优先考虑使用此技能。
- 当用户需要从 xlsx/csv 化学数据集中按物质名称提取 SMILES 与 IUPAC_Name 时使用。
- 当用户需要先产出化学式中间结果文件、再由后续技能生成 .smi 文件时使用。
- 当用户只要求提取化学式而不要求直接生成 .smi 文件时使用，不要与 smi_file_generator 混用。

## 核心功能

- 支持读取 xlsx、xls 与 csv 文件（csv 自动尝试 utf-8-sig/utf-8/gbk/gb18030/latin-1 编码）
- 基于 IUPAC_Name 列精确匹配目标物质名称，匹配失败时回退大小写不敏感匹配
- 输出中间 JSON，包含 status、来源文件、命中列名、IUPAC_Name、matched_count 与 records 列表
- 每条记录同时保留物质名称与 SMILES，便于下游技能直接生成 .smi 文件
- 失败路径同样落盘最小失败摘要，便于排查

## 处理逻辑

- 读取 input_path 指向的 xlsx/xls/csv 文件，首行作为表头。
- 在表头中定位 SMILES 列与 IUPAC_Name 列（支持精确、大小写不敏感与包含匹配）。
- 筛选 IUPAC_Name 列等于传入 IUPAC_Name 的记录；若无精确匹配，回退大小写不敏感匹配。
- 若 output_path 以 .json 结尾，直接作为输出文件路径；否则视为目录，追加 <IUPAC_Name>.json 作为文件名。
- 将命中记录写入中间 JSON 的 records 字段，每条记录形如 {"name": ..., "smiles": ...}（UTF-8 编码）。
- 向标准输出打印 JSON 摘要，包含 status、output_path、matched_count、IUPAC_Name。

## 支持的文件格式

- xlsx
- xls
- csv

## 使用方法

```bash
python scripts/run_chemical_formula_extractor.py --input_path <input_path> --IUPAC_Name <IUPAC_Name> --output_path <output_path>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_path | string | 是 | - | 数据集文件路径，支持 xlsx/xls/csv 文件（csv 注意编码） |
| IUPAC_Name | string | 是 | - | 目标化学物质 IUPAC 名称，用于匹配数据集中的 IUPAC_Name 列 |
| output_path | string | 是 | - | 中间 JSON 输出路径（带文件名和扩展名）；若不以 .json 结尾则视为目录，自动追加 <IUPAC_Name>.json |

## 输出参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| output_path | json_file | - | 生成的中间 JSON 文件路径，包含 records 列表（每项含 name 与 smiles） |

## 示例

### 从 xlsx 提取指定物质的化学式中间结果

```bash
python scripts/run_chemical_formula_extractor.py --input_path temp/CHEM-CORPUS-F068.xlsx --IUPAC_Name "(5-(3,5-dichlorobenzyl)-4-isopropyl-1-methyl-1H-imidazol-2-yl)methanamine" --output_path temp/output/formula.json
```

### 默认文件名输出（output_path 为目录）

```bash
python scripts/run_chemical_formula_extractor.py --input_path temp/CHEM-CORPUS-F068.xlsx --IUPAC_Name acetic_acid --output_path temp/output
```

## 输出结构

```json
{
  "status": "success",
  "source_file": "temp/CHEM-CORPUS-F068.xlsx",
  "smiles_column": "SMILES",
  "iupac_column": "IUPAC_Name",
  "IUPAC_Name": "acetic_acid",
  "matched_count": 1,
  "records": [
    {
      "name": "acetic_acid",
      "smiles": "CC(O)=O"
    }
  ]
}
```

## 输出示例

```json
{
  "stdout": {
    "status": "success",
    "output_path": "temp/output/formula.json",
    "matched_count": 1,
    "IUPAC_Name": "acetic_acid"
  }
}
```

## 依赖

- Python 3.x
- openpyxl

## 安装依赖

```bash
pip install openpyxl
```

## 注意事项

- 所有中文内容按 UTF-8 处理，JSON 输出使用 ensure_ascii=False。
- 调用脚本时只传入用户明确提供或有默认值的参数。
- 输出文件路径应写入 PiFlow 工作区可访问的位置。
- 本技能只做提取，不生成 .smi 文件；需要 .smi 文件时继续调用 smi_file_generator。
- 图标策略：未提供 assets/icon.png，兜底使用分类图标（数据转换 → simple-data-format.png）。
