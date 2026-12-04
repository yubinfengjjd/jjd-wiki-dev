---
name: paper-replication
description: Use when the author gives a WeChat post, link, DOI, PMID, or paper PDF and asks to replicate the original paper's computational/bioinformatics methods and publication figures (excluding wet-lab, schematic diagrams, and raw microscopy imaging), using structural-fidelity tiered sampling (Tier M default), subagent dispatch, and Coordinator self-review into Research Wiki.
---

# 文献生信方法与可视化复刻（paper-replication）

本技能将“文献线索 → 全文与附加材料归档 → 计算步骤对齐与非计算面板剥离 → 三档结构保真采样（默认 Tier M）与复刻计划 → 子代理分步执行 → 六维视觉自审 → 本地与 Wiki 双份固化”收口为可审计闭环。**湿实验（`excluded_wet_lab`）、非计算研究设计/机制示意图（`excluded_schematic`）与纯显微/IHC/mIF 影像（`excluded_imaging`）明确剔除，不复刻也不建通用模板。**

> **状态机与门禁契约 SSOT**：命令参数与 Gate 1–4 状态机细则统一维护于 `research-wiki/references/paper-workflow.md`。每次推进阶段前先运行 `rwiki paper status <paper_id> --next`（或 `rwiki paper next <paper_id>` / MCP `rwiki_paper_next`）确认当前阶段与精确下一步。

## 一、核心底线与 1:1 视觉/科学硬红线

1. **禁止降级猜全文**：只依据原文献全文 PDF + 附加材料 + 作者开源仓库复刻；遇付费墙或反爬验证立即停机，请作者提供本地文件（`rwiki paper fetch <id> --pdf <路径> --supp <路径>`）。
2. **忠于原文方法与开源仓库只读起手**：统计检验、阈值、归一化默认严格对齐原文 Methods/Supp 或 `upstream_repo/`；需因小样本调整算法时先向作者说明并获批。不盲跑未审阅的整库脚本。
3. **装包前置批次审批与原生包必装优先铁律（Gate 2，禁事前静默平替）**：开始计算或安装任何缺失 R/Python 包前，必须运行 `rwiki paper deps-check <id> --record` 整理「已装 vs 缺失包、对应步骤与风险」清单，经作者 `rwiki paper approve <id> --gate deps --by <署名>` 批准后再装入 Wiki 专用环境；严禁装入系统或课题库。**原文献核心 R/Python 包（如 `irGSEA`、`monocle`、`GseaVis`、`CellChat`、`ComplexHeatmap`、`corrplot`、`scDist`、`UpSetR`、`survminer` 等）必须在 Gate 2 呈报审批并真实尝试安装，严禁事前以“高风险/编译麻烦”静默降级平替；仅在真实安装失败、附完整报错日志并获作者批准后才允许平替；本机已安装的原生绘图包一律强制调用。**
4. **先查重再建项 & 逐 Panel 源码契约 & 禁散落探针**：新建分析分支或模板前必跑 `rwiki find` 与 `rwiki check-dup`；本地脚本按序写入 `<sources_root>/papers/<paper_id>/src/`（允许保留上游质控脚本如 `src/01_qc.R`、共享令牌/主题 `src/figures/panel_spec.yaml` + `src/figures/theme_tokens.R`、逐 Panel 原子脚本 `src/panels/<fig>/<fig>_<P>.R` 及薄拼版器 `src/figures/compose_<fig>.py`），严禁留 `chk.R`/`tmp.py` 等散落探针，收口跑 `rwiki clean`。
5. **1:1 视觉忠实度六维硬标准（D1–D6，严禁“出图就算”、“形似神不似”与“死色带”）**：
   - **D1 逐 Panel 吸管精确配色（`Per-Panel Eyedropper Hex Lock`）**：直接从原图各 Panel 像素采样精确分类 Hex、连续渐变端点（low/mid/high 与方向）、背景底色与分节横幅底色，严禁跨图套用近似色或默认色板。
   - **D2 整图（`≤ ±3%`）与逐 Panel 宽窄比例（`≤ ±8%`）锁定（`Panel BBox Lock`）**：写代码前从原图 PNG 实测各行高比、列宽比与每个 Panel 的 Bounding-Box 占比，精确写入 `patchwork::plot_layout(widths=..., heights=...)` / `cowplot` / `gridspec`，锁定 UMAP/空转 `coord_fixed()` 与热图方/扁格长宽比。
   - **D3 原生包图元结构与坐标系保真**：优先核查 `upstream_repo/` 与原图视觉特征，调用原作者专用包（如 `ComplexHeatmap`、`circlize`、`GseaVis::gseaNb`、`CellChat`、`UpSetR`、`ggVennDiagram`、`ggtern`、`ggh4x`、`ggridges`）；严禁和弦图降级条形图、带树热图去树、分块间隙热图强行合并或轨迹图用折线冒充。
   - **D4 字体族、字重、字号层级与描边线宽对齐（`Typography & Stroke Parity`）**：1:1 匹配衬线/无衬线字体族（`Times New Roman` vs `Arial`）、斜体统计符号（*P* / *R*）、Panel 粗体字母/标题/轴刻度/图例相对字号层级，以及轴线、箱体、散点黑边（`shape=21, stroke`）和分隔线粗细。
   - **D5 数据真实无死色带、无重复、无硬凑公式**：
     1. 严禁 `n_inter = len(sig)//2` 等按比例凑数字的伪统计，所有统计量须由真实数据直接算出；
     2. `00_sample_data` 必须执行**原文重点展示基因非零表达保底抽样**（固定 `seed = 42`）；
     3. 绘图前执行自动化数据断言：热图每行方差 `> 0`（拦截全零/常数“死色带”）、小提琴展示基因不全零、多子图系列不复制冒充。
   - **D6 零文字截断碰撞与 Panel 字母 100% 守恒**：所有主图 + 附图的每个字母 Panel 100% 对齐；外部受控队列不可得时显式登记 `excluded_external_cohort` 并在图面对应槽位标明原因，严禁静默删减、强行合并或复制同一数据冒充双队列。
   - **逐 Panel 独立脚本 + 无损矢量拼版 + 裁剪接触表 QA + 逐张 `review-figure` 落账**：多面板图先固化 `src/figures/panel_spec.yaml` + `src/figures/theme_tokens.R`，按 `src/panels/<fig>/<fig>_<P>.R`（或 `.py`）逐 Panel 独立脚本输出精确物理尺寸真矢量 PDF + PNG，再由薄拼版器（推荐 `PyMuPDF show_pdf_page` 无损拼版，如 `src/figures/compose_<fig>.py`）合成单页矢量整图；低配机器严格一步一跑串行渲染；视觉质检统一基于 4–6 格裁剪 1:1 并排接触表（`review/panels/<fig>_contact_sheet.png`）执行 **2 轮封顶**自审，每张目标图由 Coordinator 通过 `rwiki paper review-figure <id> --fig <fig_id> --d1 ... --d6 ... --side-by-side ... --outputs ... --scripts ... --by <署名>` 将该图全部原子面板脚本 + 薄拼版器 + 共享主题一次性落账（任一维度 `fail` 自动生成 `review/revision_rules_round<N>.md` 返修单；漏绑或私增 `src/panels/` 脚本自动触发 `unreviewed_figure_scripts` 拦截）。
   - **1:1 视觉微质感金标准（4 条硬规范）**：
     1. **外粗内细描边随原图**：严格对照 400-DPI 原图裁剪 1:1 还原描边建筑层级（原图为粗黑外框 `lwd=1.6–1.8` + 细炭灰内格线 `#3D3D3D lwd=0.7–0.8` 则绝不擅改粗白隙；原图用白间隙才用白间隙），色条配等质感粗实黑框与内刻度；
     2. **双轴粗短黑刻度线**：原图带行/列短刻度线或 `tidydr::theme_dr()` 左下短角标 L 轴时必须 1:1 补齐于独立防撞走廊；
     3. **真排版符号与扎实字重**：强制真数学上标（如 `expression(bolditalic(SPP1^"+"*TAM))` 紧致无多余空格）与标准减号 `−`（`intToUtf8(0x2212L)`），拉齐原图饱满字号字重；
     4. **饱满格内符号与单格精确长宽比（`<=1%`）**：格内 `+`/`*` 符号笔画饱满清晰（中浅色格用纯黑 `#111111`，仅极暗底才反白 `#F5F5F5`），按 400-DPI 裁剪锁定单格长宽比，统计边界与方法学披露统一写入伴随文件 `runs/<fig>_notes.md`（严禁污染图面，详见铁律 7）。
   - **原生绘图函数敏感度与计算-绘图对象直通（铁律 5）**：
     1. **视觉指纹溯源**：拆解面板前先识别原图是否由领域包原生绘图函数直接绘出（如 `irGSEA.upset` / `irGSEA.bubble` / `irGSEA.heatmap`、`GseaVis::gseaNb`、`monocle::plot_cell_trajectory`、`Seurat::VlnPlot(stack=TRUE)` + `tidydr::theme_dr`、`CellChat::netVisual_circle` / `netVisual_bubble`、`scDist::scDistPlot`、`ComplexHeatmap::Heatmap` / `oncoPrint` / `UpSet`、`corrplot`、`survminer::ggsurvplot`、`rmda::plot_decision_curve(cost.benefit.axis=TRUE)`）；
     2. **计算-绘图对象直通（Stage 5 必留原生 `.rds`）**：若某面板由包原生绘图函数出图，计算阶段除落盘冻结统计表（TSV/CSV）外，**必须同步保存对应的轻量原生结果对象 `.rds`**（如 `gseaResult`、`CellDataSet`、`irGSEA` 评分对象、`CellChat`、`survfit` 等，可先剥离大原始矩阵瘦身），严禁只导出扁平表导致绘图端被迫手搓重画；
     3. **L1 → L2 → L3 参数优先调优阶梯（Stage 6 禁无故重画）**：`L1` 必先用 `args()` / `formals()` 核查原生绘图函数全部参数并直接调参出图；`L2` 允许在原生返回值基础上叠加 `ggplot2` / 装饰修饰；仅当实测包级硬限制（如 R 4.5 崩溃或原包确实无法表达目标元素）并在 `panel_spec.yaml` 写明 `native_tier: L3` 与 `native_fn_escalation_reason` 后，才允许底层 `ggplot2` / `grid` 重建；
     4. **QA 双向门禁**：计算验收核查原生绘图所需 `.rds` 对象齐全，视觉验收拦截“已装原包且对象在手却越级跳过 L1/L2 降级手搓”。
   - **动笔前 400-DPI 视觉拓扑解剖卡与 6 维视觉 Diff 否决门禁（铁律 6）**：
     1. **开工前 6 字段视觉拓扑解剖卡**：动笔前对照 400-DPI 原图裁剪在 `panel_spec.yaml` 锁死 6 项结构化字段（`geometry_topology` 图型亚型、`frame_grid_separator` 外框/网格/物理分面、`stroke_and_outliers` 描边与 `outlier.shape = NA`、`legend_alignment` 相对热图/绘图主体居中、`palette_eyedropper` 400-DPI 吸管采色、`typography_callouts` 含标题全位置真上标 `⁺`/减号 `−` 与引导线）；
     2. **禁样式一刀切**：严禁把热图类黑外框/黑描边/白底箱线默认强套到无描边小提琴+黑点须线（`pointrange`）、独立分面点图或开放轴去离群点箱线图上；
     3. **原生结构参数必检**：先查决定视觉拓扑的高级原生参数（如 `Seurat::DotPlot(features = named_list)` 多框分面、`ComplexHeatmap::draw(align_heatmap_legend = "heatmap_center")` 色条主体居中、`gghalves::geom_half_violin()` 真拼合半小提琴）；
     4. **T3 6 维逐格视觉 Diff 否决门禁**：严禁仅凭“无重叠无裁切”放行，凡图型亚型偷换、物理分面退化为虚线、原图无离群点却满屏黑点、色条未随主体居中、吸管色阶跑偏或标题漏上标，一律判 `D1/D4 fail` 打回。
   - **图面纯净与披露分层制 + 光学字号/画布比例守恒律（铁律 7）**：
     1. **严禁画布污染（铁律 7A）**：出版图面上只允许出现原刊同类型的文字与元素，绝对禁止在图顶/图底凭空添加原文不存在的灰白色副标题、长脚注或 QA 免责说明；
     2. **披露分层强绑定**：全部方法学边界、供体/样本数细节、排除例数、探索性切点、敏感性分析与色阶截断说明必须写入每张图的伴随文件 **`runs/<fig>_notes.md`**（同步入 `source.json` / Figure Legend），图面既有标签自身保持 100% 写实零造假；
     3. **光学字号/画布比例守恒（铁律 7B）**：字号、粗斜体字重、线宽与表文/留白占比必须按 `画布物理宽 / 标准出版页宽 (~7.2 in)` 等比换算，动笔前解剖卡扩至 **8 维**（新增 `typography_optical_scale` 与 `spatial_proportion_anchors`），杜绝大画布配 6–8 pt 蚂蚁字与空旷白洞；
     4. **QA 反向纪律与双尺度验收**：严禁 QA 再要求往图面塞多余灰白字，反之成品图面见多余灰白字或在 100% 整图阅读比例下字号/比例/落位明显失衡，一律直接判 `D4/D6 fail` 打回。
   - **11 维解剖卡新增 `surface_and_background_layers`**：`panel_spec.yaml` 动笔前解剖卡在既有 10 维基础上补齐第 11 维 `surface_and_background_layers`，强制逐格核查并按 L2 1:1 复原原刊面板背景渐变（如三元图三色背景渐变）、区域底纹与软阴影层次，纳入 D1/D3 视觉审查。
   - **12 维解剖卡新增 `primitive_geometry_scale`、单卡长宽比守恒与空间朝向校验**：
     1. 动笔前解剖卡扩至 **12 维**，新增 `primitive_geometry_scale`：大画布下散点直径/描边/回归线宽、热图显式 `cell_w × cell_h` 单格长宽比（偏离原刊 `<= ±15%`）、环图/饼图/雷达 `78%–88%` 占空比与径向标尺均须按 400-DPI 实测锁死，且同篇同类图在 `theme_tokens.R` 锁定跨图统一尺寸令牌；
     2. 多卡图部分外部缺口下须保持每张单卡与内部子图原始长宽比（`<= ±15%`）并紧凑排版压缩整行外部缺口（严禁留大块空白占位框），空转/Visium 切片动笔前须对照 400-DPI 原刊校验 0°/90°/翻转组织朝向（`spatial_orientation_parity`），上述三项全部纳入 T3 `D2/D4` 一票否决红线。
   - **模板复用「骨架优先 + 皮肤 100% 随原刊」**：动笔前先用 `rwiki find` / `rwiki use` 复用成熟 `gold` 模板的原生包调用与防踩坑工程骨架，但配色、框线、网格、字体与图例四维形态（尺度/长宽比/方位/内部排布）等表层皮肤必须 100% 服从当前论文 400-DPI 原刊真值；遇新图型、新复合拓扑或迥异画风坚决按原刊 1:1 独立新写，并于 Stage 7 提炼为 `craft_tier: gold` 变体反哺扩库。
6. **以图定数硬契约（`01_analysis/panel_data_contract.yaml`）与 `T2-Panel-Readiness` 存在性门禁**：Gate 1 获批后、Stage 5 计算与 `.rds` 瘦身前，须逐图逐字母 Panel 落盘 `01_analysis/panel_data_contract.yaml`，锁定点名基因（`required_genes`）、精确通路名（`required_pathways`）、点名 TF/调控子（先查库覆盖度，必要时扩至 `DoRothEA A–E` / `CollecTRI`）与临床元数据列（`required_tfs_or_meta`）及 `export_object_and_cols`，严禁瘦身硬切误删；计算验收前须自动化执行 `T2-Panel-Readiness` 校验，确保全部内部可算项 100% 存在于 `data_small/`，漏算或误删一律在 Stage 5 拦截补算。
7. **缺口两级分流红线**：内部可算缺口（漏算通路、瘦身误删基因、TF 库范围过窄等）必回 Stage 5 补算真实数据，严禁在图面画灰框敷衍；仅客观外部不可得缺口（登录门控库、原始公开元数据确无该字段、湿实验/临床影像）才允许诚实排除，且优先紧凑重构排版并在伴随 `runs/<fig>_notes.md` 透明披露。

### Plan A 架构防漏门禁（确定性机器证据先行）

1. **计算/绘图硬解耦 + `rwiki paper visual-gate <paper_id>`**：绘图面板脚本只消费 Stage 5 冻结统计表/原生对象，严禁在 `src/panels/**/*.R` 里临时补算统计；`wilcox.test` / `t.test` / `cor.test` / `chisq.test` / `fisher.test` / `kruskal.test` 默认零容忍，仅显式 `stat_whitelist` 计数内例外。成图批次前先运行 `rwiki paper visual-gate <paper_id> [--config <yaml|json>] [--whitelist <json|yaml>] [--out <path>] [--no-write] [--json]`，机器硬门槛包括散点直径相对锚点 `<=15%` 且跨图离散 `<=5%`、热图单格长宽比 `<=25%` 且元素覆盖 `>=80%`、复合单卡长宽比 `<=20%` 且画布空洞/占位 `<=25%`、统计文字不得压数据图元、空间主轴朝向 `<=30°`。
2. **Stage 4 一次性原图预切**：在画新版图前运行 `rwiki paper slice-orig <paper_id> [--spec <yaml|json>] [--fig <fig_id>] [--image <path>] [--auto-split] [--labels A B C ...] [--trim-whitespace] [--json]`，把原图 panel 固化到 `review/orig_panels/<fig>/<panel>.png` 并写 SHA-256 `crop_manifest.json`；Stage 6 接触表直接复用该清单，禁止每次临时手裁导致 1:1 对比漂移。
3. **Stage 6 批量前 5-Prototype Calibration Sheet + `src/figures/primitives.R`**：先用统一几何原语库锁定散点、热图格、空间卡、箱线/小提琴与描边/字号令牌，绘制并验收 1 张校准样张；校准未过不得批量渲染 2 张以上目标图。
4. **Gate 3/T3 Blocking 与 Tooling-Only 严格分流 + 小批量 macro-first**：Blocking 只包括最终 PDF/统计真实性/视觉保真/隐私或 PII；接触表边角、裁切元数据等工具性瑕疵不得把已通过最终图回滚。T3 每批 `<=2–3` 张图，先看 1:1 宏观并排图与机器 `visual-gate` JSON，再进入 D1–D6 人工六维复核。
5. **Gate 1 逐图可复刻率披露**：`plan.md` Section 4 逐图填 `replicated_panels / total_panels`；凡 `replicated < total` 的客观外部缺口，必须在行内 `layout_note` 或决策节显式声明紧凑排版/单卡比例/原生比例/缺口重排，严禁静默删 panel 或留白洞。

## 二、模板槽位、Schema v2 面板清单与方法清单契约

1. **真实数据 `example/` 与 Output Slot 3 条门禁**：
   - 新增绘图模板一律建入 `wiki/templates/<short-slug>/`（不新建 `recipes/`），`example/*.csv`（`<= 500 KB`）与 `code/render.*` 必须来自该论文真实分析/补表数据并串行通过 `rwiki verify-template`。
   - 同论文视觉同质多 Panel 归并提炼为 **1 套**代表模板挂入 `(primary_method, chart_types[0])` 槽位：① 单成员禁孤立标 `variant`（须标 `default`）；② 多成员槽位有且仅有 1 个 `default`，全员声明非空 `journal_style` 与 `style_tier`；③ `variant.tags` 须包含 `default.tags[0]`。
   - `reuse_identical` 仅用于图元、多轨构图与画风完全一致的面板（须填非空 `disposition_note`；`>= 20` 计算面板且复用率 `> 80%` 触发 `WARN` 复核）；复合多轨图或显著顶刊画风差异须建 `paper_variant` 模板；强论文特异单次图记 `paper_specific_only`（`template_id: null` + `disposition_note`）。
2. **双清单与面板收据（Gate 4 `mark-ready` 前置）**：
   - 在 `methods/<workflow-id>/` 下交付 `schema_version: 2` 的 `panel-manifest.yaml`、`code/panels/` 独立脚本、`panel-receipts.json` 及 `method-manifest.yaml`（`steps[]` 含 `method_impl` / `reuse_impl` / `paper_specific_only`）。
   - 分析方法新增分支须遵守多实现槽位规则（单分支 `default`，多分支唯一 `default` + 其余 `variant` + 非空 `modality`/`language`），派审前按 `research-wiki/references/method-curation-checklist.md` 完成 8 项负面反例必测矩阵并通过 `rwiki verify-method <method_id> --impl <impl_id> --require-params-used` 生成脱敏收据。

## 三、双份目录结构与五阶段执行流

```text
<sources_root>/papers/<paper_id>/         # 本机完整复刻工程（非 Git）
├── paper.json / plan.md                  # 状态机元数据与复刻计划（人工修订 1–4 节后直接 approve --gate plan 签认）
├── intake/ (paper.pdf, supp/*)           # 原文 PDF 与附加材料
├── extracted/                            # methods_computational.md, excluded_wet_lab.md, captions.json, step_supp_map.json, pages/
├── upstream_repo/<repo_name>/            # 作者开源代码稀疏浅克隆
├── src/ (00_sample_data.*, 01_*, figures/panel_spec.yaml, figures/theme_tokens.R, figures/compose_*.py, panels/<fig>/<fig>_<P>.R, runtime.json)
└── data_small/ , runs/ (sampling_receipt.json, <fig>_notes.md) , review/ (panels/<fig>_contact_sheet.png, side_by_side.png) # 分层采样数据、采样收据/运行日志与裁剪接触表/并排审查记录
```

1. **Trace & Fetch**：`rwiki paper trace [--post-file | --doi | --pmid | --query] [--repo <url>] --json` → `rwiki paper fetch <id> [--pdf ...] [--supp ...]`。
2. **Parse**：`rwiki paper parse <id>` 提取全文与附加材料、剥离湿实验并生成步骤↔附件↔图注映射。
3. **Plan & Gate 1**：`rwiki paper plan <id>` 生成抽样策略与全图清单；默认走 **Tier M 结构保真主力档**，Gate 1（`plan.md`）必审**「采样档位（Tier S/M/F）+ 精简队列清单 + 目标上限/稀有亚群保底与预估算力耗时」**，未经特批禁默认全量拉取 10+ 队列（详见 `references/scale-down-policy.md`）。需整张排除湿实验或不可复刻图时先运行 `rwiki paper exclude <id> --fig <fig_id> --reason <说明> [--code excluded_unreproducible] [--by <署名>] [--undo]` 写入 `workflow.exclusions`；若人工精修 `plan.md` 第 1–4 节，无需重跑覆盖，直接汇报作者获批后执行 `rwiki paper approve <id> --gate plan --by <署名>` 自动签认当前磁盘 `plan.md` 摘要。
4. **Deps (Gate 2)、Subagent Dispatch & Visual Review (Gate 3)**：通过 `rwiki pack --paper <id> --role analysis|figure --target <step|fig>` 生成子代理窄任务卡（细节见 `references/subagent-orchestration.md` 与 `references/scale-down-policy.md`）；装包先过 Gate 2，成图逐张串行通过 Gate 3 六维审查。
5. **Publish & Gate 4**：完成衍生模板 `verify-template` + `mark-ready`、方法 `verify-method` + `map-method`、决策树 `scenarios/` 与课题卡 `rwiki project add-step <paper_id> ...` 后，运行 `rwiki paper publish <id> --id <workflow-slug> --title "<中文流程名>" --derived-methods ... --derived-templates ... [--check-only]`，补齐 `panel-manifest.yaml` / `method-manifest.yaml` / `panel-receipts.json`，核验 `rwiki gh guard` 与 `rwiki clean`，交作者执行 `rwiki mark-ready <workflow-slug>`（仅校验本工作流及关联派生项，不受历史无关旧页阻塞）。
