# Source -> Heater -> Flash Demo

该目录提供一个 JSON 驱动的 IDAES 流程示例。默认流程定义位于：

```text
chemical/data/examples/source_heater_flash.json
```

它定义了：

```text
Source.outlet -> Heater.inlet -> Heater.outlet -> Flash.inlet
```

Demo 不在导入模块时自动运行。迁移到 Linux 并准备好 IDAES 扩展和求解器后，在项目根目录执行：

```bash
idaes get-extensions
python -m chemical.model.demo.source_heater_flash
```

也可以传入自定义流程 JSON：

```bash
python -m chemical.model.demo.source_heater_flash path/to/flow.json
```

程序内部调用 `ChemicalFlowsheetExecutor`，因此执行过程为：

1. 读取并校验 JSON；
2. 根据组分和 PR/SRK 选择组装共享物性包；
3. 创建 `Source`、`Heater`、`Flash` IDAES 单元；
4. 用连接定义创建并展开 Pyomo `Arc`；
5. 检查自由度，按配置初始化并进行一次全局求解；
6. 输出求解状态、结构检查、物性快照和各算子端口结果。

本文件只描述运行方式；数值求解依赖 IDAES、Pyomo、IDAES extensions 以及可用的 NLP 求解器。
