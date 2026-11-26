# 课题状态、步进卡与本地经验回流（v5.9）

Research Wiki 采用轻量化双轨机制衔接课题执行现场与正式知识库，不引入脱离 Git/JSONL 标准格式的复杂事务状态库：

1. **正式 Wiki 课题步进卡（`wiki/projects/<slug>.md`）**：记录跨阶段科学假设、所用方法/模板、实跑结论与排坑边界。
2. **课题本地运行收据与经验流（`<课题>/01_analysis/` 及兼容 `<课题>/wiki-use/_project/`）**：只写课题本地目录，不触发 Wiki `save`，由 `rwiki dream`、`rwiki pack` 与 `rwiki record-method-use` 按需读取。

---

## 一、Wiki 课题步进卡命令（`rwiki project`）

所有正式课题步进卡操作统一经 `rwiki project {list,show,add-step}`（或 MCP `rwiki_add_project_step`）：

| 命令 | 写 Wiki? | 说明 |
|---|---|---|
| `rwiki project list [--json]` | 否 | 列出 `wiki/projects/*.md` 全部课题步进卡及已记录步数 |
| `rwiki project show <project_id> [--json]` | 否 | 查看单个课题步进卡正文与结构化步骤列表 |
| `rwiki project add-step <project_id> --title "<步骤标题>" [--templates "<方法或模板>"] [--observation "<观察结果与排坑>"] [--next "<下一步分支>"] [--project-title "<新卡标题>"] [--json]` | 是 | 向 `wiki/projects/<project_id>.md` 追加一条标准 3 行步进记录并自动提交 `save` |

**作者保护区约束**：
- 页面底部的 `<!-- user:start --> ... <!-- user:end -->` 为作者私有笔记区，Agent 严禁改写或在步骤字段中注入该标记。
- 读取侧（`strip_author_block_safe`）自动剥离作者保护区；对轻微空白或大小写差异（如 `<!-- user: start -->`）做配对剥离并给出告警而不截断后续正文，对未闭合或重复标记保持保守截断以防私有笔记外泄。

---

## 二、课题本地经验流（`01_analysis/lessons.jsonl`）与聚焦记忆

一线课题在 `<课题>/01_analysis/` 下维护结构化经验与运行收据，与 `research-jjd` 及历史 `wiki-use/_project/` 无缝互通：

```text
<课题>/
├── 01_analysis/
│   ├── summary.md                    # 可选：当前课题阶段摘要（供 rwiki pack 读取）
│   ├── lessons.jsonl                 # 课题经验记录（每行一条 JSON：id, claim, evidence_paths, applies_to, status）
│   └── runs/<run_id>/receipt.json    # 分析运行收据（status: completed, method_id, implementation_id 等）
└── wiki-use/
    ├── <entry_id>/                   # rwiki use 复制的独立可运行代码副本与 bindings.json
    └── _project/                     # 历史兼容目录（project.json / summary.md / runs/<run_id>/receipt.json）
```

### `lessons.jsonl` 行格式示例

```json
{"id": "L-001", "claim": "多供体单细胞差异分析须先聚合 pseudobulk 以控制假阳性", "evidence_paths": ["01_analysis/runs/run-01/deg.csv"], "applies_to": "multi-donor scRNA-seq DEG", "status": "accepted"}
```

- **离线记忆巩固（只读）**：`rwiki dream --project-root <课题目录> [--since-days 30] [--json]` 自动同时扫描 `<课题>/01_analysis/lessons.jsonl` 与历史 `wiki-use/_project/project.json`，将 `status: accepted`（或 `active`）列为候选回流提案、`pending` 列为待审项，经作者批准后再写入正式 Wiki。
- **子代理聚焦记忆包（只读）**：`rwiki pack --project <slug> --project-root <课题目录> [--stage "<阶段>"] [--max-chars 4000]` 自动合并 Wiki 课题卡、`summary.md` 与本地 `accepted` 经验，经路径脱敏后生成受控预算简报。

---

## 三、正式方法与模板使用回写

仅在任务授权明确允许写入正式 Wiki 时执行：

- **配图复用回写**：`rwiki record-use <template_id> --project <slug> --title "<课题名>" --output <课题内成图相对路径> [--method <method_id>] [--note "<说明>"]`
- **纯分析方法回写**：`rwiki record-method-use --method <method_id> --project <slug> --title "<课题名>" --project-root <课题目录> --run <run_id> [--note "<说明>"]`
  - 按序核验 `<课题>/01_analysis/runs/<run_id>/receipt.json`、历史 `<课题>/wiki-use/_project/runs/<run_id>/receipt.json`；两条路径都必须存在真实收据文件且含明确成功状态（`status`/`state` 为 completed/success/succeeded/pass/passed/ok 或 `exit_code=0`）与方法/实现绑定（`family_id`/`method_id` 命中方法 ID，方法页声明实现时 `implementation_id` 必须命中其一）。收据缺失、拼错 run id、空 `{}` 收据、失败/未绑定收据或不存在的目录一律拒登。
