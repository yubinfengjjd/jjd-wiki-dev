# 科研知识库 · agent 维护规则（v5.8，2026-11-23）

作者的个人科研 LLM Wiki：互链 Markdown 页面 + 可执行分析方法 + 多画风绘图模板 + 思路分支树（Playbook）。
任何 agent 统一经 `rwiki <命令>`（即 `wiki.py <命令>`，参数以 `--help` 为准）操作。本文件只保留**底线、分层与路由**，细粒度契约由 `rwiki lint` 校验、详则按需读技能目录 `references/` 与 `paper-replication/SKILL.md`。

## 记忆分层与目录

- **原始层（只读）**：上游快照（`config.sources_root`）、画廊（`config.gallery_root`）、`*/source/` 原字节。
- **现场层（课题本地）**：`<课题>/01_analysis/lessons.jsonl`、`<课题>/01_analysis/runs/`（及历史兼容 `<课题>/wiki-use/_project/`，不进 Wiki `save` 链）。
- **知识层（本目录）**：编译后的互链 Markdown 与受控代码资产。
- **常驻索引与日志**：`index.md`（活跃主干）、`index-archive.md`（只读历史 `recipes/` 冷索引）、`catalog.jsonl` 均由 `save` 重建；`log.md` 只追加，可经 `rwiki log-rotate` 按月归档至 `logs/YYYY-MM.md`；均不手改。

| 位置 | type | 内容 |
|---|---|---|
| `sources/<id>.md`、`sources/<id>/items.jsonl` | source | 来源登记（URL、commit、SPDX 许可、trusted）与 L0 目录项 |
| `templates/<id>.md`、`templates/<id>/` | template | **统一绘图模板**（不再新建/区分 L1/L2）：`spec.json`、`code/`、`example/`、`runtime.json`、`verify/`；支持多顶刊画风（`style_tier: default\|variant` + `journal_style`） |
| `methods/<id>.md`、`methods/<id>/` | method | 分析方法家族（`analysis`/`workflow`/`technical`）：笔记、可选 `source/`、`code/`、`runtime.json`、`verification/`、`figure_relations`、`next_steps` |
| `scenarios/<id>.md` | scenario | 思路分支树（Playbook）：`picks` 与 `steps` DAG（支持多上游 `requires` 与 `subtree`） |
| `interfaces/<slug>.md` / `chart-types/<slug>.md` | interface / chart-type | 标准中间表列契约 / 图型概念页 |
| `projects/<slug>.md` | project | 课题研究走线实录卡（科学假设、方法/模板、实跑结论与排坑边界） |
| `recipes/<id>.md`、`layouts/<id>.md` | recipe / layout | 只读历史归档模板与画廊版式记录（不再新建） |

## 状态、验证与门禁口径

- **状态与可执行分离**：`template`、`method`（及历史 `recipe`）状态为 `draft` / `ready` / `archived`，`ready` 仅表示作者确认；**能否执行只看当前版本收据**——模板看 `verify/` 回放收据（Windows R 4.5.0 `rlang` 退出崩溃但成图完整落盘须如实记录，禁伪造 `exit_code: 0`），分析方法逐分支看 `rwiki verify-method <method_id> --impl <impl_id> [--require-params-used] [--check-determinism]` 签发的 `verification/<impl_id>.json`（无机器绝对盘符路径，绑定 `runtime.json` 闭包 SHA256）。缺收据不得声称已验证可运行。
- **槽位与拓扑硬门禁（由 `rwiki lint` 强拦）**：
  - 同一 `(primary_method, chart_types[0])` 输出槽位允许多套顶刊风格并存，同一 `analysis` 方法允许多模态/多语言 `implementations[]` 并存；单成员禁孤立标 `variant`，多成员须有且仅有 1 个 `default` 并齐备元数据与主标签对齐（细则以 `rwiki lint` 报错及 `references/method-families.md` 为准）。
  - 单 panel 约束：每个 `templates/<slug>/` 对应一个逻辑 panel，严禁整篇论文多 Panel 拼图直接做单模板。
  - `rwiki lint` 同步校验 `scenario.steps` 无环/无悬空、论文 `panel-manifest.yaml`（Schema v2）与 `method-manifest.yaml` 完整性。

## 收录与复利流程（「三查一记」+ 默认双层入库）

每次入库默认同时交付 **方法理论层 + 代码复用层** 并同步前端展示；只归档源码或只写理论不算完成。

1. **来源登记**：`source add` → `source fetch` → `source scan`。
2. **一查方法库**：按研究问题、输入单位、估计目标与算法假设归并既有规范 `analysis` 家族；新算法挂为 `implementations[]` 分支，串联流程记 `workflow`，源码/环境适配记 `technical`。原代码原字节入 `source/`，参数化入 `code/`，写 `runtime.json` 并逐分支 `verify-method`，缺包/未跑写精确 `not_run`。
3. **二查模板库**：先 `rwiki check-dup`；同论文视觉同质多 Panel 归并提炼为 **1 套**代表画风挂入对应输出槽位（`default` 或 `variant`），使用真实数据 `example/` 并逐个串行 `verify-template`，目视核对无误后经 `rwiki map-method` 建双向关联。绘图代码在方法页用 `code_roles: [visualization]` + `theory_methods` 登记（仅作发现入口）。
4. **三查分支树 & 四记课题卡**：挂载到既有 `scenarios/` 分支树；完整复刻文献沉淀 `projects/<paper_id>.md` 实现“通用回流、特例隔离”。
5. **作者确认与前端验收**：`check-entry` → `save` → `lint`（0 ERROR）→ 浏览器/API 核对展示与代码查看下载 → 作者批量确认 `mark-ready <id…>`。修改技能/前端源码须构建并经 `tools/deploy.py` 同步与哈希核验。

## 检索、调用与子代理聚焦

- 常规链路：`find` → `show` → `use` → `render` / 方法调用；课题选型/出图/收尾前可先运行只读 `rwiki flow route`（零样本泄漏表头嗅探 + 防跳步检查清单，歧义停机）。推荐前必读“适用 / 不适用 / 输入”，给作者 1–3 候选与画风差异并等选择；不猜列、不静默改统计。
- **子代理聚焦记忆包**：派生子代理或进入具体阶段前，用 `rwiki pack --project/--scenario/--method/--paper [--role analysis|figure] [--stage …] [--project-root …]` 生成受控字符预算的只读简报，避免子代理重读全库。
- 课题数据、脚本、成图留在课题目录；任务授权正式写 Wiki 时才 `record-use` / `record-method-use`。

## 环境、装包审批与文献复刻

- `wiki.py` 用专用 Python；R/Python 运行不联网装包，临时与缓存写工作盘（禁写系统盘路径进 Wiki）。
- **装包前置审批铁律**：无论常规 `deps --install` 还是文献复刻，开始计算或装任何新包前，必须整理「已装 vs 缺失包、对应分析步骤与兼容风险」清单，**先征得作者明确同意后再装入 Wiki 专用环境**；不装进课题或系统库。缺包写 `not_run`，失败写 `fail`，严禁伪造或近似顶替。
- **文献复刻工程**：本机全集放 `<sources_root>/papers/<paper_id>/`（`intake/`、`extracted/`、`upstream_repo/`、`src/`、`data_small/`、`runs/`、`review/`，严禁散落临时脚本），Wiki 存档经 `rwiki paper publish` 同步 `source/`、`code/`、`verification/`（受 5 MB 门禁）；视觉 1:1、Panel 完整、排除枚举与前端实测硬红线见 `paper-replication/SKILL.md`。

## 底线（不能破）

1. 来源快照与原始层只读：保留原字节、哈希、许可证；`recipes/*/source/`、`methods/*/source/`、画廊不改。
2. `<!-- user:start -->` 与 `<!-- user:end -->` 之间是作者内容，agent 一字不改、不移动；`<!-- facts:start -->`…`<!-- facts:end -->` 只由脚本生成；frontmatter 的 `status`、`favorite`、`archived_from` 只经 `wiki.py` 或网页改。
3. 不编造数据、文献、收据或适用结论；没跑写“未跑”，不确定写“待作者确认”。
4. 改变统计逻辑、补缺失算法、改分组含义，或缺原始数据需要估读、合成时，先问作者。
5. 列映射显式写（内部字段 → 作者列）；不猜列、不补值、不换算单位、不聚合。
6. 知识库所有知识默认保存 Git（含源码、复用代码、公开示例、画廊知识、模板与验证材料）；私有数据、口令、token、私钥与本机配置不进 Git、不推送；保留原许可证、署名、来源与用途限制，不因保存 Git 改变许可。
7. 网页服务只接受本机访问，不为外部访问放开。

## 页面写什么

- **判断优先**：只写会改变下一个 agent 行动的结论（适用/不适用/输入含义/知识关联检查），背景链接回来源。
- `tags` 严格用受控词表（`config.taxonomy`）；`keywords` 仅填方法/算法/包/数据集/通路/图型术语（禁混入公众号、推广词或无意义日期）；`purposes` 仅用于 `analysis` 方法。
- `id` 冻结；`title` 为 8–20 字中文内容名（不拼来源/版本/项目名）；正文链接用相对 Wiki 根双链 `[[templates/<id>|显示名]]`，frontmatter 存裸值不存链接。方法—图关系只在方法侧 `figure_relations` 维护。

## Git、清理、体检与离线记忆巩固

- 写操作最后执行 `save "<说明>"`（仅提交 Wiki 子树）；本地日常直接 `save`，推送 GitHub 或大改走 GitHub Flow（`references/github-workflow.md`），`owner-approved` 仅作者网页添加。严禁在主检出切换 `legacy/master`。`pre-push` 拦截 `legacy/*`、敏感信息、超限文件与本机绝对路径。
- **清理收口**：禁留散落探针脚本、临时调试截图（如 `tests/e2e/shots/`）、`Rplots.pdf`、`t06-ui-*` 与过期一次性计划（归档至 `docs/archive/`）；交付前跑 `rwiki clean --apply`。
- **结构体检 vs 离线记忆巩固（Dreaming）**：
  - `rwiki lint` 只查结构与收据一致性；待办用 `pending --json`，确认前用 `check-entry <id>`。
  - `rwiki dream [--since-days 30] [--project-root <课题>]` 为**只读离线巩固提案**（绝不自动改正式 Wiki）：回读近期日志、课题走线卡排坑、本地 `01_analysis/lessons.jsonl`（兼容 `_project/project.json`）、验证陈旧度与历史配方覆盖，产出优先提案交作者拍板回流。
  - `rwiki log-rotate [--apply]` 按月归档历史 `log.md` 至 `logs/YYYY-MM.md`，保持活跃日志精简。

## 细则路由（research-wiki 技能目录 `references/`）

| 文件 | 什么时候读 |
|---|---|
| `sources-and-recipes.md` | 来源登记、适配器、L0/历史配方运行器、收据、`use` 副本、装包审批、`restore`、待办 |
| `input-binding.md` / `adaptive-sizing.md` | 列映射 `bindings`、长宽整理、模板组数与尺寸适配 |
| `minimal-runtime.md` / `code-assets.md` | `runtime.json`、独立性证据、R 模块封装、原生代码与网页查看 |
| `method-families.md` / `method-curation-checklist.md` / `knowledge-linking.md` | 方法家族、多实现槽位、派审前 8 项负面反例必测矩阵、验证收据、`figure_relations` 与画风槽位 |
| `project-reuse.md` / `project-state.md` | 课题选型适配、本地 `_project` 状态层、`lessons` 评审与恢复 |
| `llm-wiki-mode.md` / `github-workflow.md` | LLM Wiki 三层与网页删除/Obsidian；GitHub Flow、风险档与 CI 跳过范围 |
| `paper-workflow.md` | 文献复刻 8 阶段状态机与 Gate 1–4 门禁（`rwiki paper`）；Agent 课题只读路由（`rwiki flow route`） |
