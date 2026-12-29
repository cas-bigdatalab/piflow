---
name: AggregateLai
name_zh: 全域叶面积指数汇总
version: 1.0.0
description: 按有效像元数加权汇总兰州、塔什干、加德满都的 LAI，并输出简单平均值。
tag: 统计分析
input_params:
- name: lanzhou
  name_zh: 兰州分区统计
  role: input_data
  type: json_file
  required: true
  description: 兰州的 LaiLocal 输出 JSON
- name: tashkent
  name_zh: 塔什干分区统计
  role: input_data
  type: json_file
  required: true
  description: 塔什干的 LaiLocal 输出 JSON
- name: kathmandu
  name_zh: 加德满都分区统计
  role: input_data
  type: json_file
  required: true
  description: 加德满都的 LaiLocal 输出 JSON
- name: output
  name_zh: 全域统计
  role: output_data
  type: json_file
  required: true
  description: 全域叶面积指数汇总结果 JSON
  default: scene2_lai_summary.json
output_params:
- name: output
  name_zh: 全域统计
  role: output_data
  type: json_file
  required: true
  description: 全域叶面积指数汇总结果 JSON
  default: scene2_lai_summary.json
---

# 全域叶面积指数汇总

三个端口分别接入对应分区的 LaiLocal.output。按各分区上报的四位小数均值和有效像元数加权，分区接错或重复会报错。仅依赖 Python 标准库。
