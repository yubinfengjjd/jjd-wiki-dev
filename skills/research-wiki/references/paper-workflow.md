# 文献复刻状态机与 Agent 课题调用路由契约（v5.9 SSOT）

本文件随 `research-wiki` 技能经 `tools/deploy.py` 同步至全部 6 个 Agent 宿主端，作为**文献复刻状态机（`rwiki paper`）**与**课题只读路由（`rwiki flow route`）**的唯一命令与门禁契约。

---

## 一、文献复刻确定性状态机（`rwiki paper`）

### 1.1 不可逆事实与实时状态计算

- `<sources_root>/papers/<paper_id>/paper.json` 采用同目录临时文件 + `os.replace` 原子写与单调 `revision` 乐观并发检查。
- `rwiki paper trace` 遇已有同 `paper_id` 工作区时默认**合并保留**已有 `steps` / `figures` / `cloned_repos` / `supp_files` / `workflow`，仅显式传 `--force-reinit`（且自动备份 `paper.json.bak.<ts>`）才重置。
- `paper.json.workflow`（Schema v1）**只记录不可逆事实**（`approvals[]`、`figure_reviews{}`、`figure_review_log[]`、`exclusions[]`、`empty_figures_signoff`、`publish_recovery`），**绝不持久化 `current_stage` 或 `stale` 布尔值**；所有阶段、卡点与失效原因均由 `rwiki paper status <id> --next`（或薄别名 `rwiki paper next <id>`）**实时只读计算**。
- 与前端 `papers_api.py` 100% 解耦：`papers_api.py` 永不读取 `paper.json`。

### 1.2 无死锁 8 阶段与 4 道人工闸门

| 闸门 | 命令与校验口径 | 防死锁与失效规则 |
|---|---|---|
| **Gate 1：复刻计划审批** | `rwiki paper exclude <id> --fig <fig_id> --reason <说明> [--code excluded_unreproducible] [--by <署名>] [--undo] [--json]` → `rwiki paper approve <id> --gate plan --by <署名> [--expect-revision N] [--expect-digest <sha>] [--note …] [--revoke]` | 校验上游 `intake_digest` 与 `parse_digest` 未漂移，且磁盘 `plan.md` 非空、具备合法 Markdown 标题与章节结构；**人工精修 `plan.md` 第 1–4 节后无需重跑 `plan` 覆盖，直接执行 `approve --gate plan` 即计算并签认当前磁盘 `plan.md` 的 `plan_decision_block_sha256`**；整张不可复刻/湿实验图可通过 `rwiki paper exclude` 写入 `workflow.exclusions`（支持幂等更新与 `--undo` 恢复），自动纳入 Gate 1 投影摘要并从 Gate 3 目标图剔除。`--expect-revision` 与 `--expect-digest` 在交互式 CLI 下可选（传入时严格执行并发/TOCTOU 精确匹配）；仅勾选第 5 节复选框不触发失效，替换 PDF/附件或重跑 `parse` 立即失效。 |
| **Gate 2：依赖检查与装包审批** | `rwiki paper deps-check <id> [--record] [--json]` → `rwiki paper approve <id> --gate deps --by <署名> [--expect-revision N] [--expect-digest <approval_digest>]` | 依赖 SSOT 优先级：`src/runtime.json` 声明优先 > `src/` 静态扫描（剥离 R 注释与字符串）> 正文仅入 `mentions`。Python 校验 `find_spec` + `packages_distributions()`；R 静态校验 `Meta/package.rds` + `DESCRIPTION`。**原生包必装优先（禁事前静默平替）**：原文献核心 R/Python 包（`irGSEA`/`monocle`/`GseaVis`/`CellChat`/`ComplexHeatmap`/`corrplot`/`scDist`/`UpSetR`/`survminer` 等）须呈报审批并真实尝试安装，仅真实安装失败附报错日志并获批方可平替，本机已装原生绘图包强制调用。存在缺失依赖包时 `--expect-digest <approval_digest>` 必填且必须与 `deps-check` 当前批次摘要精确一致（省略或错配一律拒绝）；零缺包时可省略，传入仍强制比对。 |
| **Gate 3：逐图六维视觉复审** | `rwiki paper review-figure <id> --fig <fig_id> --d1 pass\|fail … --d6 pass\|fail --side-by-side <rel> --outputs <rel…> (--scripts <rel…> \| --no-scripts-reason <说明>) [--round N] [--note …] [--batch <json>] [--skip-empty <reason>] [--expect-revision N] --by <署名>` | 禁止 `--pass-all` 与 `approve --gate visual`；主图/附图稳定分号（`fig01` vs `sfig01`）；校验**每一张计划目标图**具备显式 D1–D6 `pass`、可解码 `side_by_side`（多面板图推荐 4–6 格裁剪 1:1 接触表 `review/panels/<fig>_contact_sheet.png`，2 轮封顶 QA）、非空 `--outputs` 及声明 `--outputs`/`--scripts` 的字节 SHA-256 一致性。**原生支持逐 Panel 独立脚本工作流**：先写 `src/figures/panel_spec.yaml` + `theme_tokens.R`，按 `src/panels/<fig>/<fig>_<P>.R`（或 `.py`）输出物理尺寸真矢量 PDF + PNG，由薄拼版器（推荐 `PyMuPDF show_pdf_page` 无损拼版，如 `src/figures/compose_<fig>.py`）合成整图；`--scripts` 支持同时绑定 `src/panels/<fig>/*.R` + 薄拼版器 + 共享主题（同时向后兼容单文件 `src/figures/<fig>.R` 与唯一活动附图短前缀 `src/panels/sfig01/`），严格拦截跨图/主附图/多源歧义/已排除图错绑，并自动扫描 `src/panels/` 漏绑或私增脚本计入 `unreviewed_figure_scripts`；不拦截上游质控脚本（`src/01_qc.R`）或共享主题脚本；已提供有效 PNG/JPEG 成图时自动跳过冗余 `pymupdf` 栅格化检查；0 计算图须显式 `--skip-empty`。 |
| **Gate 4：发布与作者确认** | `rwiki paper publish <id> --id <wf> --title … [--check-only]` → `rwiki paper status <id> --next` → 作者 `rwiki mark-ready <wf>` | `--check-only` 与正式发布共用门禁（校验 Gates 1–3、衍生模板 `ready`、衍生分析分支 `verified`、`src/` 含 `src/panels/` 与 `src/figures/` 无散落探针或硬编码本机路径、查重）；当存在 `src/panels/` 时自动将逐 Panel 脚本连同 `src/figures/` 拼版器、`theme_tokens.R` 与 `panel_spec.yaml` 零重写同步归档至 `methods/<wf>/code/panels/` 与 `code/figures/`；`--force` 仅跳过查重，**永不跳过 Gates 1–3**；`workflow_pre_ready_errors` 默认 `include_global_lint=False`，**仅校验目标 workflow 及其自身关联的面板/方法清单、收据与衍生模板/方法**，避免历史旧页面无关告警阻塞新流程 `mark-ready`。 |

### 1.3 Plan A 架构防漏门禁（视觉保真机器证据契约）

1. **计算/绘图硬解耦、统计卫生与确定性几何阈值**：`src/panels/**/*.R` 只负责绘图，禁止未经白名单批准调用 `wilcox.test`、`t.test`、`cor.test`、`chisq.test`、`fisher.test`、`kruskal.test`；扫描器剥离 R 注释与字符串，未列出脚本默认允许次数为 0。统一机器门禁命令为 `rwiki paper visual-gate <paper_id> [--config <yaml|json>] [--whitelist <json|yaml>] [--out <path>] [--no-write] [--json]`，退出码 `0` 表示通过、`1` 表示失败；报告写 `runs/visual_fidelity_gate.json`（或 `--out`）。PyMuPDF 矢量阈值为散点直径相对锚点 `<=15%`、跨图直径离散 `<=5%`、热图单格长宽比偏差 `<=25%`、预期元素覆盖 `>=80%`、复合单卡长宽比偏差 `<=20%`、画布空洞/占位面积 `<=25%`、统计注释不得压数据图元、空间切片 PCA 主轴角度差 `<=30°`。
2. **Stage 4 原图 panel 一次性预切**：`rwiki paper slice-orig <paper_id> [--spec <yaml|json>] [--fig <fig_id>] [--image <path>] [--auto-split] [--labels A B C ...] [--trim-whitespace] [--json]` 生成 `review/orig_panels/<fig>/<panel>.png` 与原子更新的 SHA-256 `crop_manifest.json`；所有相对路径限制在 paper workspace 内。Stage 6 接触表必须优先复用该清单，不得反复手工裁切原图。
3. **Stage 6 5-Prototype Calibration Sheet**：批量画目标图前先建立 `src/figures/primitives.R` 统一几何原语/尺寸令牌，并产出 1 张 5-prototype 校准样张验证散点、热图格、空间卡、箱线/小提琴等基础形态；校准失败不得进入批量渲染。
4. **Gate 3/T3 小批量 macro-first 与 Blocking 边界**：T3 每批 `<=2–3` 张图，先审机器 `visual-gate` 报告与 1:1 宏观并排，再执行 D1–D6；最终 PDF、统计真实性、视觉保真和 PII 属于 Blocking 问题，接触表角落伪影等 tooling-only 问题不得回滚已通过最终图。
5. **Gate 1 逐图可复刻率披露**：`plan.md` Section 4 使用 `replicated_panels / total_panels` 逐图披露；`replicated_panels < total_panels` 的客观外部缺口必须在行内或决策节声明 `紧凑`/`compact`/`单卡比例`/`原生比例`/`缺口`/`external gap`/`重排` 之一的紧凑原生排版方案。旧版无表 `plan.md` 继续兼容；一旦填表，计数与缺口声明即由 `rwiki paper approve <id> --gate plan` 强校验。

### 1.4 子代理窄任务卡（`rwiki pack --paper`）

- 派生分析或绘图子代理前运行：`rwiki pack --paper <paper_id> --role analysis|figure [--target <step_id|fig01>] [--max-chars 4000]`（或 MCP `rwiki_pack`），只读输出带字符预算与路径脱敏的聚焦简报。

---

## 二、Agent 课题调用只读路由（`rwiki flow route`）

### 2.1 三大剧本与防跳步边界

- `rwiki flow route --list`：列出 `analyze`、`plot`、`closeout` 三剧本及核心原则。
- `rwiki flow route --mode auto|analyze|plot|closeout --intent "<需求>" [--data <csv/tsv>] [--has-header | --no-header] [--encoding utf-8-sig|utf-8|gb18030] [--project <slug>] [--project-root <dir>] [--method <id>] [--limit 3] [--since-days 30] [--json]`
- **严格只读、零业务状态写入、兼容挂载数据盘（NTFS Junction / 符号链接挂载卷）与 `light` 检出**。
- **歧义停机**：`mode=auto` 遇空意图或同时命中的多模态歧义意图时返回 `needs_clarification: true` 与 `actions: []`，绝不猜测剧本。
- **100% 真实 CLI `argv`**：输出的建议动作均对应 `rwiki.cli.build_parser()` 中真实存在的子命令，由 `engineering_guard` 自动核验。
- **`<= 64 KB` 标准库 `csv.reader` 脱敏表头嗅探**：默认严格 `utf-8-sig`（旧版中文表显式 `--encoding gb18030`，禁用 `latin-1` 静默兜底）；**未显式传参时默认自动识别非数值标识符表头（如 `gene, log2FC, padj`），使 `rwiki flow route --mode plot --data deg.csv` 直接填充精确同名 `bindings_draft`**，同时支持 `--no-header` 处理无表头矩阵、全程**零原始样本行外泄、零本机绝对路径外泄**。
- **`analyze` / `plot` / `closeout`**：`analyze` 隔离 `verified_candidates` 与 `opportunity_candidates`；`plot` 按 `(primary_method, chart_types[0])` 聚合 `default` + `variant` 画风；`closeout` 汇总本地 `01_analysis/lessons.jsonl`（兼容 `_project`）、课题卡与 `rwiki dream` 提案。

### 2.2 MCP 工具边界

- 暴露全部 10 个工具（`rwiki_next`、`rwiki_search`、`rwiki_show`、`rwiki_render_code`、`rwiki_dispatch`、`rwiki_add_project_step`、`rwiki_dream`、`rwiki_pack`、`rwiki_paper_next`、`rwiki_flow`）；文献状态机与课题路由经 MCP 保持只读，永不代签人工门禁。
