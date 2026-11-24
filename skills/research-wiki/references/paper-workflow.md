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

| 闸门 | 命令与校验口径 | 防误伤失效规则（决策级字节哈希） |
|---|---|---|
| **Gate 1：复刻计划审批** | `rwiki paper approve <id> --gate plan --by <署名> [--expect-revision N] [--expect-digest <sha>] [--note …] [--revoke]` | 绑定完整上游链路（`intake_digest` + `parse_digest` + `plan.md` 1–4 节决策正文 + `steps`/`figures`/`scale_down_strategy`/`exclusions`）；**仅勾选第 5 节复选框不会触发失效**，替换 PDF/附件、删除解析文件、重跑 `parse` 或改写 1–4 节决策正文立即失效。 |
| **Gate 2：依赖检查与装包审批** | `rwiki paper deps-check <id> [--record] [--json]` → `rwiki paper approve <id> --gate deps --by <署名> --expect-digest <approval_digest>` | 依赖 SSOT 优先级：`src/runtime.json` 声明优先（严格校验语言键，`upstream_repo` 仅作提示）> `src/` 静态扫描（词法级剥离 R 注释与字符串）> 正文仅入 `mentions`（不触发门禁）。Python 用 `[config.python_exe, "-I", "-c", …]` 校验 `find_spec` + `packages_distributions()`；R 校验 `rscript_exe` 可用并静态验证 `Meta/package.rds` + `DESCRIPTION`（零 R 执行、路径脱敏 `<r_lib0>`）。存在缺包时 `--expect-digest` 强制必填以锁定精确批次。 |
| **Gate 3：逐图六维视觉复审** | `rwiki paper review-figure <id> --fig <fig_id> --d1 pass\|fail … --d6 pass\|fail --side-by-side <rel> --outputs <rel…> (--scripts <rel…> \| --no-scripts-reason <说明>) [--round N] [--note …] [--batch <json>] [--skip-empty <reason>] --by <署名>` | 禁止 `--pass-all` 与 `approve --gate visual`；主图/附图稳定分号（`fig01` vs `sfig01`）；PIL 真实图像解码校验 + 强绑定成图与绘图脚本（`src/figures/` 存在未绑脚本即拦截）+ 整批原子校验与工作区跨进程锁；单图 `fail` 幂等按 `fig_id` 更新 `review/revision_rules_round<N>.md`，已 `PASS` 图锁定；`rubric_version` 升级失效；0 计算图须显式 `--skip-empty`。 |
| **Gate 4：发布与作者确认** | `衍生 paper_variant 模板 verify-template 并 mark-ready` → `rwiki paper publish <id> --id <wf> --title … --check-only` → `rwiki paper publish …` → `rwiki paper status <id> --next`（执行 `pre-ready` 检查）→ 作者 `rwiki mark-ready <wf>` | `--check-only` 与正式发布共用严格检查（校验 Gates 1–3、衍生模板 `ready`、衍生分析分支 `verified`、`src/` 无散落探针/符号链接/盘根及绝对路径、查重）；`--force` 仅跳过查重，**永不跳过 Gates 1–3**；工作区锁 + 仓库锁内暂存并支持提交后元数据异常安全对账恢复；单条与批量 `mark-ready` 均强制执行 workflow `pre-ready`（v2 `panel-manifest.yaml` + `method-manifest.yaml` + 逐面板 `panel-receipts.json`）。 |

### 1.3 子代理窄任务卡（`rwiki pack --paper`）

- 派生分析或绘图子代理前运行：`rwiki pack --paper <paper_id> --role analysis|figure [--target <step_id|fig01>] [--max-chars 4000]`（或 MCP `rwiki_pack`），只读输出带字符预算与路径脱敏的聚焦简报。

---

## 二、Agent 课题调用只读路由（`rwiki flow route`）

### 2.1 三大剧本与防跳步边界

- `rwiki flow route --list`：列出 `analyze`、`plot`、`closeout` 三剧本及核心原则。
- `rwiki flow route --mode auto|analyze|plot|closeout --intent "<需求>" [--data <csv/tsv> [--has-header]] [--encoding utf-8-sig|utf-8|gb18030] [--project <slug>] [--project-root <dir>] [--method <id>] [--limit 3] [--since-days 30] [--json]`
- **严格只读、零业务状态写入、兼容 `light` 检出**（`light` 下未下载资产标 `not_checked_in_light_checkout`）。
- **歧义停机**：`mode=auto` 遇空意图或同时命中的多模态歧义意图时返回 `needs_clarification: true` 与 `actions: []`，绝不猜测剧本。
- **仅输出真实存在的 CLI `argv`**：严禁输出不存在的 `rwiki project record-run` 等死命令。
- **流式脱敏表头嗅探**：上限 500 行 / 2 MiB / 60 列（报告 `total_columns`、`columns_truncated`），默认严格 `utf-8-sig`（旧版中文表显式 `--encoding gb18030`，**严禁 `latin-1` 静默兜底**），**默认 `has_header=false` 合成 `col_1..col_N`（仅显式传 `--has-header` 才透出脱敏表头，绝不泄漏无表头首行隐私样本、零预览行、零本机绝对路径）**。
- **`analyze`**：严格隔离 `verified_candidates` 与 `opportunity_candidates`（`not_run`）。
- **`plot`**：按 `(primary_method, chart_types[0])` 槽位聚合 `default` + 可选 `variant` 画风，并仅对精确同名列生成 `bindings_draft`（未知列为 `null`，附量纲/单位核对提醒，绝不猜列）。
- **`closeout`**：只读汇总本地 `_project`、Wiki 课题卡与 `rwiki dream` 提案，输出待作者授权回写清单。

### 2.2 MCP 工具边界

- 仅暴露只读工具：`rwiki_paper_next`、`rwiki_flow` 与扩展后的 `rwiki_pack`（支持 `paper_id`/`role`/`target`）。MCP 永不代签人工审批，也不写入正式 Wiki。
