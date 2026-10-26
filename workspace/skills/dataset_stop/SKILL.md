---
name: dataset_stop
description: 数据集输入算子。用于从工程 workspace/dataset 目录加载指定数据集文件，并向下游算子提供数据引用。该算子没有上游输入，必须作为 DAG 的起始节点使用。
name_zh: 数据集输入算子
input_params:
  - name: dataset_path
    name_zh: 数据集文件路径
    role: data
    type: string
    required: true
    description: 数据集文件相对路径（相对 workspace/dataset 目录），如 CHEM-CORPUS-F068.xlsx
  - name: output
    name_zh: 数据集文件输出路径
    role: output_data
    type: string
    required: true
    description: 数据集文件输出相对路径(参数值默认与dataset_path一致)
output_params:
  - name: output
    name_zh: 数据集文件输出路径
    role: output_data
    type: string
    description: 数据集文件输出相对路径
tag: 输入
publisher: COMMUNITY
---

# dataset_stop

用于作为 DAG 的起始节点，从工程 `workspace/dataset` 目录加载指定数据集文件，并把文件复制到引擎给定的 `output` 绝对路径，供下游节点引用。

## 使用方式

```bash
python scripts/run_dataset_stop.py \
  --dataset_path <dataset_path> \
  --output <output>
```

## 参数说明

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `dataset_path` | string | 是 | 数据集文件相对路径（相对 `workspace/dataset` 目录），如 `CHEM-CORPUS-F068.xlsx` |
| `output` | string | 是 | 数据集文件输出相对路径(参数值默认与dataset_path一致) |

## 注意事项

1. 该算子没有上游输入，必须放在流程起始位置。
2. `dataset_path` 为用户/前端传入的相对路径，脚本会到 `workspace/dataset/<dataset_path>` 查找源文件。
3. `output`必须要填写，不能为空或者空字符串，参数值默认与 `dataset_path` 一致，脚本会把源文件复制到引擎给定的 `output` 路径，供下游节点引用。
4. 脚本把源文件复制一份到 `output` 指定的位置，不修改源数据集文件。
