# GitHub CI

本仓库统一维护可复用的 GitHub Actions 验证流程，以及用于生成项目独立流程、本地 Git 钩子、Changelog 和内置环境同步脚本的 Codex Skill。环境同步由仓库内置的 shell/Python 模块完成，不依赖第二个 Skill。

[Skill 使用说明](skills/github-ci/SKILL.md)

## 新项目模板

将下方调用示例固定到审核过的提交后放进 Node 项目模板，即可跨账号复用公开验证工作流。模板派生的仓库无需安装 Skill；首次启用前检查组织 Actions 允许列表。默认仅执行验证。

需要部署的模板可在仓库根目录预览：

```sh
python3 ~/Codex/github-ci/skills/github-ci/scripts/init.py --shared --deploy --staging develop --require APP_ORIGIN --require CLOUDFLARE_API_TOKEN
```

按项目调整必填字段并确认后追加 `--apply`。已有入口不会被覆盖；升级已派生项目时可用 Dependabot 对 github-actions 依赖提出版本更新，合并后生效。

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
