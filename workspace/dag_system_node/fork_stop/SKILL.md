---
name: fork_stop
description: DAG 分流算子。用于将一个输出参数分流，为多个下游算子提供数据源引用。只有在同一个参数需要被多个节点引用时才使用。本算子不作为大模型生成流水线使用，仅供后端与执行引擎使用。
name_zh: 分流
input_params:
  - name: file_path
    name_zh: 输入文件路径
    role: input_data
    type: string
    required: true
    description: 输入文件路径
output_params:
tag: 流程控制
node_category: system
publisher: COMMUNITY
---

# fork_stop

用于作为 DAG 的数据源分流节点，接收一个上游算子输出作为输入数据源，并暴露 输出参数端口 向多个下游节点提供数据源输入。fork_stop属于特殊的系统节点，他的输出参数数量、输出参数名称都是动态可变的，由用户具体定义或由后端生成。

