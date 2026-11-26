# GitHub 流程、推送防泄漏与 CI 门禁

知识库日常维护可在本地 `main` 直接通过 `rwiki save "<说明>"` 提交；开发仓库大改、多 Agent 隔离并行开发或向 GitHub 远端推送时，使用标准 Git Worktree + `gh` CLI Pull Request 流程，并配合 `rwiki gh` 本地安全门禁。

## 一、`rwiki gh` 本地防泄漏与作者块门禁

`rwiki gh`（即 `wiki.py gh`）提供两个纯本地、零网络依赖的确定性门禁子命令：

| 命令 | 参数 | 用途 |
|---|---|---|
| `rwiki gh guard` | `[--range <rev-range>] [--pre-push <remote> <url>] [--sync-ignore]` | 推送前防泄漏扫描：拦截私有数据目录、密码/令牌/私钥、课题本地状态 `wiki-use/_project/`、超限大文件（默认 > 5 MB）及本机硬编码绝对路径；`--sync-ignore` 清理旧许可排除托管块；不带 `--range` 时默认扫描 `HEAD --not --remotes` |
| `rwiki gh protect-baseline` | `[--check]` | 生成或核验 `.protected-hashes.json`（逐文件校验 `<!-- user:start --> ... <!-- user:end -->` 作者保护区 SHA-256 字节基准）；`--check` 输出 `OK` 表示零篡改 |

- 豁免规则：仓库根 `.push-guard-allow` 仅允许豁免 `abs-path` 与 `size`（格式：`abs-path|size <glob> # 理由`），私有数据、课题数据与密钥永不可豁免。
- 全局参数 `--wiki-root <目录>` 可覆盖 `config.json` 的 `wiki_root`（优先级：`--wiki-root` > 环境变量 `RWIKI_WIKI_ROOT` > `config.json`）。

## 二、本机环境：`config.json` 的 `env` 段

`wiki.py` 在执行命令前按 `config.json` 的 `env` 段准备进程环境，并将 `stdout`/`stderr` 统一配置为 UTF-8：

```json
"env": {
  "vars": {"HTTPS_PROXY": "http://127.0.0.1:<端口>", "GH_PROMPT_DISABLED": "1"},
  "path_prepend": ["<GitHub CLI 安装目录>"]
}
```

- `vars`：仅在当前进程环境未定义同名变量时补充；禁止覆盖 `RWIKI_AGENT`、`RWIKI_WIKI_ROOT`、`RWIKI_VAULT_ROOT`、`GIT_*` 或 `PATH`。
- `path_prepend`：将存在的目录按序前置到 `PATH`。

## 三、隔离 Worktree 开发与 GitHub PR 流程

1. **创建隔离工作树**：开发代码改动从 `main` 派生独立 Git Worktree（`git worktree add <sibling-path> -b <branch> main`），不直接污染主检出。
2. **本地自检与防泄漏扫描**：
   ```powershell
   rwiki lint --ci
   rwiki gh guard --range origin/main..HEAD
   rwiki gh protect-baseline --check
   ```
3. **提交与 PR 评审**：使用标准 `git push -u origin <branch>` 与 `gh pr create` 提交 PR，按 `.github/pull_request_template.md` 填写关联 Issue、改动摘要、CI 测试结果、本地专属验证与受保护字节核验；独立审查最多 2 轮封顶。
4. **跨端部署同步**：合入 `main` 且工作区干净后，运行 `tools/deploy.py` 同步全部技能副本并执行 `--verify-only` 哈希核验。

## 四、CI 改动范围分级（`ci/ci_scope.py`）

`.github/workflows/ci.yml` 始终运行 job 并上报状态（不使用 workflow 级 `paths` 过滤以免 PR 卡在 Pending），通过 `ci/ci_scope.py` 输出步骤级条件：

- `schedule` / `workflow_dispatch`：全量运行 `pytest -m "not r and not compose and not local"`、前端测试、`rwiki init` + `rwiki lint` 与 `rwiki gh guard`。
- `pull_request`：修改 `.github/workflows/` 或 `ci/` 时全量；仅改文档（`review/`、`archive/`、`docs/*.md`、根目录 `*.md`）跳过重步骤；改 `frontend/` 或 `apps/web/` 触发前端测试；其余代码与技能改动触发 `pytest`。
- `push`（`main`）：仅跑轻量门禁检查。
- **严禁在主检出切换 `legacy/master`**：查看历史仅用 `git log` / `git show` 或独立 worktree。
