---
name: research-wiki
description: Use when the author wants a template, figure or analysis method from their 科研知识库 (LLM Wiki), such as 找模板、按场景推荐、出图、换数据套用、找分析方法、课题还能做什么分析; when ingesting open-source code libraries (开源库入库, e.g. FigureYa) or replicated figures (复刻图入库); for 处理待办 and 知识库体检 (lint). Also use it when sci-figure-replica finishes a replication (ingest-figure) and when medfig-render or medpaper-pipeline reach a drawing step (查模板 before drawing). Any agent (Claude Code, Codex, Kiro, opencode) calls it through rwiki find / show / use; the optional GitHub Issue/PR flow is wiki.py gh.
---

# 科研知识库（research-wiki）

作者的 LLM Wiki：统一 **「绘图模板（`templates/`）」**、分析方法（`methods/`）、思路分支树（`scenarios/`）与数据接口（`interfaces/`）。不再区分 L1 配方与 L2 模板，新增绘图模板一律建入 `templates/`（一类图允许多套顶刊风格并存，用 `style_tier: default|variant` + `journal_style` 区分）；`L0` 为来源目录项（未建页），`recipes/` 为只读历史归档模板目录（保留磁盘文件不断链，逐步迁移至 `templates/`）。你只用命令操作，不必读 `rwiki/` 源码。

## 怎么调用

- `rwiki` 在 PATH 上时直接 `rwiki <命令>`（PowerShell 用 `rwiki.cmd`，Git Bash 用 `rwiki`）。不在 PATH 时用专用解释器：

  ```powershell
  $env:TEMP=$env:TMP='E:\research-wiki-env\tmp'; $env:MPLCONFIGDIR='E:\research-wiki-env\tmp\mpl'
  $rw = 'C:\Users\86186\.codex\venvs\research-wiki\Scripts\python.exe'
  & $rw -X utf8 '<本技能目录>\wiki.py' <命令> …
  ```

- 参数以 `rwiki <命令> --help` 为准；命令输出里的 `wiki.py …` 换成 `rwiki …` 即可。
- 写页面、收录或改状态前读总库 `AGENTS.md`（路径 = 本技能 config.json 的 `wiki_root`），底线以它为准。

## 日常：找到并调用（flow route → find → show → use）

0. `rwiki flow route [--mode auto|analyze|plot|closeout] --intent "<需求>" [--data <csv/tsv>] [--has-header | --no-header] [--project <slug>] [--project-root <dir>]`（及 MCP `rwiki_flow`）：只读防跳步路由与 `<= 64 KB` 流式脱敏表头嗅探（默认自动识别非数值标识符表头并生成精确同名 `bindings_draft`，无表头矩阵支持 `--no-header`，零样本行泄漏、兼容挂载盘与 `light` 检出、歧义时主动停机澄清）；`closeout` 复用 `dream` 输出授权回写清单。
1. `rwiki find <场景/图型/分析名…> [--kind method|template|recipe|scenario|interface|chart-type|project|layout|source|item] [--scope knowledge|source] [--runnable]`：默认对完整知识正文按章节做离线 BM25 检索，页面合并后显示命中章节、片段和匹配原因；相关性优先。`source` 只搜索本机已下载的代码和来源说明。
2. `rwiki show <id>`：用途、适用/不适用、输入、许可、最近运行。读完再给作者 1–3 个候选与差异，等作者选；已有选择就复用。
3. `rwiki use <id> --project <课题目录>`：代码复制到 `<课题>\wiki-use\<名>\`，不改 Wiki。L0 条目要求来源 trusted。
4. 按副本里的 `RWIKI-USE.md` 换数据：绘图模板把 `bindings.draft.json` 改成 `bindings.json`（内部字段 → 作者列）；历史归档模板（`recipes/`）替换同名输入文件、保持列格式。含义、单位、粒度不清先问。
5. 运行：绘图模板 `rwiki render <id> --data <目录> --out <目录> --bindings <bindings.json>`；方法在课题环境调用 `code\` 入口；历史归档模板副本 `rwiki run --dir <副本>`。
6. 打开图看一眼；没有看图能力就把目视检查写成待办。数据、脚本、成图都留在课题目录。
7. 任务授权包含正式 Wiki 写入时才回写：`rwiki record-use <模板 id> --project <slug> --title … --output <png>`；只做了分析用 `record-method-use`。只记路径与判断。

medfig-render、medpaper-pipeline 出图前先 `rwiki find`：有可用绘图模板（或历史归档模板）就给作者候选（含同图型不同顶刊风格），没有就照常出图。按列名或研究问题初筛也可用 `suggest` / `suggest-methods` / `suggest-pipeline` / `discover-methods`；查看方法或场景下游分支及步骤前置红线（`preconditions`）用 `rwiki next <方法或场景id>`；课题步进卡用 `rwiki project {list,show,add-step}`，课题本地经验写 `<课题>\01_analysis\lessons.jsonl`。见 references/project-reuse.md、references/project-state.md。

### 统一检索与轻量检出

`catalog.jsonl` 继续用于目录、分类浏览和旧入口；`find` 同时检索正式知识正文，不再仅限目录摘要。

`find --json`、网页全库搜索和 `GET /api/search` 使用同一检索核心。静态检索使用同源导出快照；其中的运行资格有导出时间，复用前必须通过本机重新核对。图样仅供参考，不因搜到它而获得可运行资格。

区分“未下载”“文件缺失”和“当前运行证据无效”；未下载不能记作算法或科学验证失败。搜索和打开页面均不下载资产或运行科研代码。作者明确调用 `rwiki assets fetch <id>`、网页“下载资料”或 `rwiki use` 时，才补齐条目及声明依赖；不自动安装包。轻量检出只做查找和课题复用，正式写入、保存和确认前运行 `rwiki checkout --profile full`。详细边界见 [search-and-checkout.md](references/search-and-checkout.md)。

## 入库：开源库与复刻图（画廊是来源之一）

1. 登记来源（作者同意收这个库）：`rwiki source add <id> --title … --url … --license <SPDX> --adapter figureya [--trusted] [--cite …]` → `rwiki source fetch <id>` → `rwiki source scan <id>`（生成 L0 目录）。
2. 新建模板一律归入 `templates/`（不再新建 `recipes/`，也不区分 L1/L2）：按主题挑缺口条目或文献面板，先 `rwiki check-dup --kind template|method --title … [--primary-method …] [--chart-type …]` 查重；一类图允许多套不同顶刊风格模板并存（用 `style_tier: default|variant` + `journal_style` 区分），高相似正当变体须传 `--dedup-note "<风格/结构差异说明>"`，严禁完全冗余克隆；新建模板严格使用规范短 slug（禁含 `fy-`/`figureya`/`v2`/`plus`/`--`）。
3. 模板构建与方法映射：`rwiki scaffold-template <模板id> --native --primary-method <方法id> --chart-type <slug> --title <中文名>`（或将历史 `recipes/` 归档条目迁移为模板 `scaffold-template <归档id> --from-recipe --id <语义slug> --chart-type <slug> --title …`）→ 写 `code\`、`example\` 与 spec → `rwiki deps <id…>` 列缺包、待作者按批批准后 `--install` → `rwiki verify-template <模板id>` → `rwiki mark-ready <模板id>`。批量核对方法域归属与 `figure_relations`/`next_steps` 用 `rwiki map-method` / `rwiki curate-audit`。复刻图：sci-figure-replica 复刻后 `rwiki ingest-figure <画廊条目>` → `rwiki scaffold-template <版式id> --chart-type … --panels …`（相同画法用 `attach-template`）→ `verify-template` → `mark-ready`。
4. 现有 `recipes/` 下历史归档模板只读保留以维持既有链接，如须补跑/核对历史收据可使用 `rwiki run <id…>`，逐步按需迁入 `templates/`。同槽位换主推模板用 `rwiki promote-default <模板id> [--craft-tier gold] [--journal-style <风格>]`：目标升为 `style_tier: default`、同槽其余降为 `variant` 并补齐主推标签。
5. 方法与生信思路分支树：按 AGENTS.md 四步（读目的与输入 → 查库语义去重 → 提炼与验证 → 知识整合与确认），骨架用 `rwiki scaffold-method`；新分析方法须维护 `figure_relations` 与 `next_steps`，并在 `scenarios/` 主干决策树或专题子树（支持多上游 `requires: [...]`）挂载分支，课题完成时沉淀 `projects/<slug>.md` 走线实录卡。

细节见 references/sources-and-recipes.md 与 references/method-families.md。

## 默认双层入库与前端同步（2026-11-02）

作者要求：每次入库默认交付代码复用层与方法理论层，并实际同步前端展示。方法理论含目的、输入单位、假设/统计边界和输出含义；代码保留原语言、原字节来源与显式可复制入口、最小闭包、runtime.json、当前逐分支收据。缺包或未运行如实写 not_run；只有理论来源时标明代码缺口，不虚构实现。

继续遵循方法语义去重：analysis 为规范理论家族，workflow/technical 资料关联既有家族。irGSEA/SCP 等原生绘图与自定义函数分开，优先复用，不为展示凑模板。方法页 `code_roles: [visualization]` 显式进入图库“绘图代码”；`theory_methods` 仅指向理论资料，不授予接口直连或科学验证。

收尾顺序：逐页 check-entry → save → lint → 核对实际 API/前端显示与代码查看/下载。改前端时构建并通过 tools/deploy.py 同步安装副本；浏览器实际核对方法库检索、图库对应入口、详情分支/缺包标识。只报告本地提交不算完成前端同步，未操作界面时不得声称已展示。

## 待办、体检、记忆巩固与 Git

- “处理待办”：`rwiki pending --json` 列出 agent 动作与待作者确认项；继续已有草稿，不重复新建。确认前 `rwiki check-entry <id>` 查缺项。
- **离线记忆巩固（Dreaming）与聚焦记忆包**：
  - `rwiki dream [--since-days 30] [--project-root <课题>] [--out <外部路径>]`：只读回放近期日志、课题走线卡排坑、本地 `01_analysis/lessons.jsonl`（兼容 `_project/project.json`）、验证陈旧度与历史配方覆盖，生成回流提案交作者拍板（严禁自动改正式 Wiki）。
  - `rwiki pack --project/--scenario/--method [--stage <关键词>] [--project-root <课题>] [--max-chars 4000]`：按字符预算装配面向单阶段/子代理的只读聚焦简报（同时经 MCP `rwiki_pack` / `rwiki_dream` 暴露）。
  - `rwiki log-rotate [--keep-days 30 --keep-entries 100] [--apply]`：按月将历史 `log.md` 归档到 `logs/YYYY-MM.md`（默认 dry-run）；只读历史 `recipes/` 索引已拆离至 `index-archive.md`。
- `rwiki lint` 只查结构（`rwiki lint --ci` 同步运行工程守卫检查）；`rwiki clean`（默认预览，`--apply` 执行）清理过期临时目录、UI 冒烟目录与已退役探针残留，开发或文献复刻收口前须运行核对。写操作最后 `rwiki save "<说明>"`（多数命令自带）；本地 main 可直接 save。
- 推送 GitHub 前使用 `rwiki gh guard [--range origin/main..HEAD]` 扫描敏感信息与硬编码本机路径，并用 `rwiki gh protect-baseline --check` 核验作者保护区字节基准；隔离 Worktree 与 PR 流程见 references/github-workflow.md。
- `config.json` 的 `env` 段给出代理与工具路径（`vars`、`path_prepend`），`wiki.py` 启动时自动设置。

## 常见错误

- 用 config 里的 `python_exe` 跑 wiki.py：报 `No module named 'yaml'`（那是模板出图用的解释器）。
- 没 `show` 就推荐，或推荐后不等作者选就开始做。
- 按列名相似猜列，或在 bindings 里补值、换算、聚合；改统计逻辑、分组含义前不先问。
- 往课题环境装包，或未经作者按批次批准就 `deps --install`。
- 把课题数据、脚本、成图写进知识库目录。
- 手改 `<!-- user:start -->` 区块、facts 区块或 frontmatter 的 status/favorite。
- 遗漏知识代码或泄漏敏感信息：作者 2026-11-02 要求所有知识默认保存 Git（包括 GPL/CC 源码、复用代码、公开示例、模板资源和验证材料）；私有数据、密码、私钥不进 Git。保留原许可证与来源；save 清理旧许可排除块。
- 在主检出检出 `legacy/master`（会删掉本地画廊与维护记录）。
- 临时文件、缓存写到 C 盘。

## references（按需读）

- references/sources-and-recipes.md：来源、L0 目录与历史归档模板（recipes/）、运行器、收据、use 副本、装包审批、restore、许可、catalog 字段、画廊来源、确认与待办
- references/input-binding.md：bindings 与长宽整理
- references/adaptive-sizing.md：模板组数与尺寸适配
- references/minimal-runtime.md：`runtime.json` 与独立性证据
- references/method-families.md、references/knowledge-linking.md：方法家族、验证收据、`figure_relations`
- references/code-assets.md：原生代码与网页查看代码
- references/project-reuse.md、references/project-state.md：课题推荐、适配与课题状态层
- references/llm-wiki-mode.md：LLM Wiki 模式、网页删除与预览、Obsidian
- references/github-workflow.md：GitHub Flow、gh 子命令、风险档与门禁、env 段、CI 跳过范围
- references/paper-workflow.md：文献复刻 8 阶段状态机与 Gate 1–4 门禁（`rwiki paper status --next` / `deps-check` / `approve` / `review-figure` / `publish --check-only`，v2 面板与步骤清单双向核对 `.R`/`.py` 脚本覆盖）、子代理任务卡（`rwiki pack --paper`）与课题只读路由（`rwiki flow route`）的 6 端统一契约 SSOT
- `paper-replication` 技能 & `rwiki paper`：文献复刻的视觉 1:1、Panel 覆盖、排除枚举、真实数据与前端实测规则见 `skills/paper-replication/SKILL.md`；命令与状态机契约以 `references/paper-workflow.md` 为 6 端 SSOT。

