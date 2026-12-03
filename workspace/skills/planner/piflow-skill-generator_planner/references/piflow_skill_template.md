# PiFlow Skill 通用模板

生成新技能时优先参照此模板。模板是技能生成的**第一骨架**：先决定 `SKILL.md`、`skill.json`、参数契约、脚本入口和资源分层，再把用户确认的信息、成功流程、已有脚本或旧 skill 中真正有用的事实填入对应位置。不要把相似 skill 当作默认底稿整体改写。

路径约定：deepagent 虚拟文件环境以 `workspace` 为根。`write_file`/`read_file` 等工具调用时使用相对于 workspace 根的虚拟路径（如 `skills/generated/<skill_name>/`），不要添加 `workspace/` 前缀。Shell 命令默认使用 `--output-root skills/generated`。不要把技能写入仓库外层或重复嵌套的 workspace 路径。

使用本模板时，遵循以下优先级：
- 第一优先级：模板本身定义的 frontmatter 形状、正文章节顺序、`skill.json` 字段和资源目录分层；
- 第二优先级：用户明确确认的业务需求、参数、输入输出结构、成功流程和已有脚本；
- 第三优先级：仅在模板未覆盖必要细节时，局部参考现有 skill 的实现方式。

## SKILL.md Frontmatter

```yaml
---
name: <skill_name>
name_zh: <技能中文名>
description: <说明技能能力，并包含收敛后的触发语义；仅写用户明确指定或任务完成后需要沉淀的触发场景>
version: 1.0.0
input_params:
  - name: input_path
    type: string
    required: true
    description: 输入文件路径
output_params:
  - name: output_path
    type: json_file
    description: 输出文件路径
tag: <DAG 面板技能类型>
---
```

字段规则：

- `name` 必须与目录名一致，且使用大驼峰命名（UpperCamelCase / PascalCase），直接拼接单词，不使用下划线或连字符，例如 `MetaTagAggregator`。
- `name_zh` 必须与中文名一致。
- `description` 必须包含“做什么”和“何时使用”，且“何时使用”应收敛到手动指定或任务完成后的沉淀场景。
- `version` 默认 `1.0.0`。
- `tag` 表示 DAG 面板中的技能类型，当前入库逻辑会读取为 `skill_type`。
- `SKILL.md` frontmatter 的参数只包含 `name`、`type`、`required`、`default` 和 `description` 等文档契约字段，禁止包含 `role`。
- `role` 是 `skill.json` 的 DAG 元数据，必须保留并使用 `input_data`、`output_data` 或 `data`。
- 生成 `skill.json` 时，根据参数的 `type`、`name` 和 `description` 推断 `role`；不要仅根据参数所在数组的位置机械填写。
- `input_path`、`source_dir` 这类输入数据文件或目录通常使用 `input_data`。
- `output_path`、`report_path` 这类输出落盘路径通常使用 `output_data`，即使它们出现在 `input_params` 中作为脚本入参传入也一样。
- `output_format`、`threshold`、`max_rows` 这类配置项通常使用 `data`，不要因为名字中带 `output` 就误判。
- 若某个输出参数只是标量结果、统计值、状态位或普通文本摘要，而不是文件/目录/报告工件，通常使用 `data`。

## SKILL.md Body

推荐章节顺序：

```markdown
# <skill_name> 技能

## 功能说明

用 1 到 2 段说明技能能力、适用对象和输出结果。

## 触发条件

- 当用户明确要求“生成 skill”“保存为 skill”“把这次流程沉淀成 skill”时使用此技能。
- 当某次真实任务已经完成，且需要把已验证成功的处理流程保存为 skill 时使用此技能。
- 不要因为当前任务看起来复杂、可能复用、或暂时能力不足，就默认优先触发此技能。

## 核心功能

- 功能点 1
- 功能点 2
- 功能点 3

## 使用方法

```bash
python scripts/<script>.py --input_path <输入> --output_path <输出>
```

## 参数说明

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| input_path | string | 是 | - | 输入文件路径 |

** 务必记住采用下划线而非连字符作为参数名称，且参数名称必须与 `skill.json` 中的 `input_params`、`output_params` 保持一致。**

## 示例

```bash
python scripts/<script>.py --input_path input.json --output_path output.json
```

## 输出格式

说明输出文件、目录结构或 JSON 结构。

## 注意事项

- UTF-8 读写中文内容。
- 输出目录不存在时应自动创建。
- 图标策略必须明确：要么提供 `assets/icon.png` 作为主图标，要么明确声明使用分类图标作为兜底图标。
```

可按技能复杂度增删章节：

- 数据质控类技能可增加 `处理逻辑`、`支持的文件格式`、`输出示例`。
- 文档解包/打包类技能可增加 `输出结构`。
- 依赖较多的技能可增加 `依赖`。
- 规则较长时将细节放入 `references/`，正文只说明何时读取。

### 失败路径约束（不写到文件，仅作为设计原则）

如果该 skill 会生成报告文件或其他结果工件，则失败路径也必须可观测、可追溯。入口脚本应优先捕获异常并尽可能写出最小失败摘要和问题清单，明确失败步骤、原因和上下文，再返回非零状态码；不要只覆盖成功路径，而在失败时直接抛异常退出。

### 更有效的自测引导（不写到文件，仅作为设计原则）

推荐在技能完成后至少执行以下自测：

- 对入口脚本和内部模块运行 `python -m py_compile ...`，确认没有语法错误。
- 准备一组最小正常输入，实跑入口脚本，确认关键输出工件会被真实写出。
- 再准备一组失败样例，例如缺少核心输入、错误配置或严格模式触发，确认脚本以非零状态码结束，同时能落盘最小失败摘要和问题清单。
- 核对 `skill.json` 中声明的输出参数，在正常和失败两条路径下都具备可观测结果。

### 分层调用建议（不写到文件，仅作为生成器设计原则）

如果技能生成器本身承担“生成内容”和“注册到系统”两类职责，优先拆成两层：

- 生成层：只负责产出技能目录与文件内容，不修改系统全局索引。
- 注册层：只负责把已经生成好的技能注册到列表、图标或其他全局元数据。

在需要兼顾易用性时，可以再保留一个一键封装入口，按“生成层 -> 注册层”的顺序调用。这样更适合 agent 在不同场景下做：

- 先生成草稿，再审核，再注册
- 只补注册
- 只重生成内容但不触碰全局状态

无论使用哪一层，生成结果都应先对齐模板结构，再吸收成功流程或现有脚本中的事实；不要从现有 skill 的外观出发倒推模板。

## skill.json

```json
{
  "name": "<skill_name>",
  "display_name_en": "<SkillName>",
  "version": "1.0.0",
  "description": "<技能描述>",
  "language": "python",
  "script_path": "scripts/run_<skill_name>.py",
  "entrypoint": "python scripts/run_<skill_name>.py",
  "input_params": [
    {
      "name": "input_path",
      "role": "input_data",
      "type": "string",
      "required": true,
      "description": "输入文件路径"
    }
  ],
  "output_params": [
    {
      "name": "output_path",
      "role": "output_data",
      "type": "json_file",
      "description": "输出文件路径"
    }
  ],
  "command_template": [
    "python",
    "{script_path}",
    "--input_path",
    "{input_path}",
    "--output_path",
    "{output_path}"
  ]
}
```

`skill.json` 应与 `SKILL.md` 中的 `name`、`version` 和参数名称保持一致；`role` 仅保留在 `skill.json`。生成后目录应位于 `<workspace>/skills/<skill_name>`，并包含 `SKILL.md` 与 `skill.json`。
