# GitHub CI

本仓库统一维护可复用的 GitHub Actions 验证流程和配置驱动发布引擎，以及用于生成项目独立流程、本地 Git 钩子和 Changelog 的 Codex Skill。Deploy 通过 `.github/config-sync.json` 把 GitHub Environment 注入的配置校验并路由到 provider，不依赖 `github-env-sync` 内核。基础工作流不依赖其他 Skill；只有显式启用本地 `--env-sync` Hook 时才复制已安装 `github-env-sync` 的同步内核。

[Skill 使用说明](skills/github-ci/SKILL.md)

## 新项目模板

将下方调用示例固定到审核过的提交后放进 Node 项目模板，即可跨账号复用公开验证工作流。模板派生的仓库无需安装 Skill；首次启用前检查组织 Actions 允许列表。默认仅执行验证。

旧项目部署可在仓库根目录预览：

```sh
python3 ~/Codex/github-ci/skills/github-ci/scripts/init.py --shared --deploy --staging dev_ci --require APP_ORIGIN --require CLOUDFLARE_API_TOKEN
```

按项目调整必填字段并确认后追加 `--apply`。已有入口不会被覆盖；升级已派生项目时可用 Dependabot 对 github-actions 依赖提出版本更新，合并后生效。

配置驱动项目先提交 `.github/config-sync.json`，再运行：

```sh
python3 ~/Codex/github-ci/skills/github-ci/scripts/init.py --shared --deploy --staging dev_ci
```

### 独立三工作流与一键入口

需要独立 `Verify`、`Config`、`Deploy` 工作流或快速验证时，可用项目原子脚本生成并行 Verify（会增加 runner 用量）：

```sh
python3 ~/Codex/github-ci/skills/github-ci/scripts/init.py \
  --workflows --staging dev_ci --parallel-verify --require BETTER_AUTH_SECRET
```

- `--parallel-verify`：忽略 `ci:verify`/`check`，按原子脚本拆成并行 `checks`（lint、locale:check、typecheck）、`unit`（test）、`build`（build:ci/build）job。
- `--verify-script ci:verify`：显式指定完整验证脚本，适合 `check` 混入本地 E2E/Playwright 的项目；也可先提供 `ci:verify`。
- `--code-review`：生成 `.githooks/pre-commit`、`.githooks/install` 与默认审查器 `.githooks/lib/review.py`。提交前设置 `REVIEW_MODE=staged`：项目有 `ci:review` 时优先使用，否则默认审查器调用已登录的 Codex CLI 审查暂存区 diff，报告写入 `docs/reviews/code-review-<timestamp>.md`，发现 medium/high/critical 问题或 `verdict=fail` 时阻止 commit。当前只做本地提交前门禁，不生成 CI review job；安装 hook 运行 `.githooks/install`。
- 独立工作流的 Config 默认只接收必填字段，可与 Verify 并行运行。`--config-check` 额外执行项目的只读 `ci:config`，该步骤会接收 schema 声明的可选字段。请确保脚本只做校验，不写入远端。
- `--strict-deploy` 要求手动发布也通过 Verify 和 Config。默认手动发布跳过 Verify，仍要求 Config 成功。
- `--auto-deploy-var AUTO_DEPLOY` 只在仓库变量为 `true` 时允许推送触发发布。生产自动发布仍须显式启用 `--auto-prod`。
- `--verify-push dev_ci` 增加单独验证的分支。可重复传入 `--push-path` 筛选 Verify 和 Deploy 的 push 事件。PR 不受该筛选影响。用 `--deploy-name` 保留外部工具依赖的部署任务名称。
- 项目存在 `.github/config-sync.json` 时，会同时复制 `.github/github-ci/deploy.py` 和 `.github/github-ci/config_contract.py`，使用 manifest 驱动发布。

也可使用快捷命令 `github-ci-init`（已安装到 `~/.local/bin`，软链到 `scripts/init-project.sh`），只传项目名即可使用默认并行方案：

```sh
github-ci-init picplay-app          # 预览，终端确认后写入
```

等价的脚本路径调用为：

```sh
bash ~/Codex/github-ci/skills/github-ci/scripts/init-project.sh <项目名或路径> [init.py 参数...]
```

项目名会优先解析为 `~/Codex/<项目名>`，也支持当前目录下的项目或显式路径。传入 `--shared`、`--workflows`、`--mode` 等显式模式时，脚本会把参数原样交给 `init.py`（默认的 `--parallel-verify --staging dev_ci` 不再自动追加）。项目需具备 `package.json`、唯一锁文件、`.env.github.example`，以及 `.github/config-sync.json` 或 `ci:deploy` 脚本。托管文件有差异时先运行 `init.py --upgrade` 预览，确认后再加 `--apply`；不要直接覆盖或手工合并。

提交并合并分支可使用：

```sh
github-ci-commit picplay-app "ci: update workflow"
```

它会执行 `git add -A`、正常触发 pre-commit review、提交当前分支、合并到 `dev_ci`/`main` 并逐个推送；不会使用 `--no-verify`。等价脚本调用为 `bash ~/Codex/github-ci/skills/github-ci/scripts/commit-merge.sh <项目名或路径> "<提交信息>"`。

## 可复用 Node 验证

Call this workflow from a project with one npm, pnpm or Yarn lockfile and a
`package.json` at the root or in `working-directory`. Pin pnpm or Yarn in
packageManager. The workflow runs available lint, locale:check, typecheck, check
and test scripts, followed by build:ci or build.
It requires read access to the caller's contents. Pass no deployment secrets.
For a package in a subdirectory, pass `working-directory`; it must be a relative
path that stays inside the caller's checkout.

Replace FULL_COMMIT_SHA with the reviewed 40-character commit ID.

```yaml
name: CI
on: [pull_request, push, workflow_dispatch]
permissions:
  contents: read
jobs:
  verify:
    uses: HelmAIlabs/github-ci/.github/workflows/verify.yml@FULL_COMMIT_SHA
    with:
      node: 24
      working-directory: .
```

This repository's `verify` matrix calls `verify.yml` itself
against npm, pnpm, Yarn Classic and Yarn Berry fixtures. The fixtures have no
dependencies and check the install, script discovery and build order through the
same reusable workflow used by callers. The `skill` job calls the same workflow
against the repository root to run the complete generator, hook and environment
sync regression suite. The `lint` job installs a checksum-verified `actionlint`
release, validates the repository workflows and reruns the regression suite with
generated workflow validation enabled.

## 网站与 SEO Onsite

通用 CI 流程不包含 SEO 监控。接入中央 SEO Onsite 后，GA4/GSC 资源在 Google
侧准备并授权，站点在平台后台或 MCP 登记，报告由平台每天采集；网站仓库无需
新增 cron、旧版监控 workflow 或 Google 凭据。生产发布通知是在现有 Deploy
成功之后追加的可选步骤，不是独立流程。

默认提交审查静默等待，每个差异块保留前后各 12 行上下文。可用 `CODE_REVIEW_TIMEOUT_SECONDS` 设置 Codex 执行时限（整数秒，默认 180，范围 1–3600）。超时会阻止提交，POSIX 系统同时终止该审查进程组。自定义 `ci:review` 自行管理超时。

项目 `ci:review` 只在 HEAD、暂存区和工作区的 scripts 一致时运行。首次添加或修改审查命令时使用内置审查。二进制内容需由项目审查器处理或显式排除，`REVIEW_EXCLUDE_PATHS` 接受冒号分隔的文件和目录路径。
