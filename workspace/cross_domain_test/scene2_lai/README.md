# 场景 2 · 三分区 LAI 测试

将 cross_domain_test、skills/LaiLocal 和 skills/AggregateLai 按相同的相对路径复制到三个节点的 workspace 下。LaiLocal 依赖 NumPy 和 Pillow，反演系数随算子存放在 assets/lai_coeff.json。

每个 RemoteSourceStop 的 output 接一个 LaiLocal 的 ndvi。保留 TIFF 文件名，算子据此识别分区。将各 LaiLocal 的 output 接到 AggregateLai 对应的输入端口。

| 节点 | RemoteSourceStop.file_path | 汇总输入端口 | 预期 LAI 均值 |
| --- | --- | --- | ---: |
| 兰州 | workspace/cross_domain_test/scene2_lai/ndvi_lanzhou.tif | lanzhou | 0.5869 |
| 塔什干 | workspace/cross_domain_test/scene2_lai/ndvi_tashkent.tif | tashkent | 1.4900 |
| 加德满都 | workspace/cross_domain_test/scene2_lai/ndvi_kathmandu.tif | kathmandu | 2.4685 |

AggregateLai.output 输出 JSON。每个分区有 10000 个有效像元，总数为 30000。按原算法先将分区均值保留四位小数，再按有效像元数加权，预期 lai_mean_area_weighted 和 lai_mean_simple 均为 1.5151。

三个节点各有全套测试数据，单看结果无法确认计算位置。验证跨域执行时，核对两个非主节点的子 DAG 运行记录，确认各自执行了 LaiLocal，主节点执行了 AggregateLai。
