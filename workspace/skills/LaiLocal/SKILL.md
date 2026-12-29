---
name: LaiLocal
name_zh: 分区叶面积指数计算
version: 1.0.0
description: 读取单个分区的 NDVI 栅格，用内置系数逐像元计算 LAI，输出分区统计 JSON。
tag: 统计分析
input_params:
- name: ndvi
  name_zh: 分区 NDVI 栅格
  role: input_data
  type: file
  required: true
  description: 单波段 float32 TIFF，保留测试集原始文件名
- name: output
  name_zh: 分区统计
  role: output_data
  type: json_file
  required: true
  description: 分区叶面积指数计算结果 JSON
  default: scene2_lai_local.json
output_params:
- name: output
  name_zh: 分区统计
  role: output_data
  type: json_file
  required: true
  description: 分区叶面积指数计算结果 JSON
  default: scene2_lai_local.json
---

# 分区叶面积指数计算

使用 NumPy 和 Pillow 读取场景 2 的 TIFF。依据文件名 ndvi_<分区>.tif 识别分区，使用 assets/lai_coeff.json 的系数和裁剪范围。忽略无效像元，输出均值、最大值、有效像元数和源文件摘要。
