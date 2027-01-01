---
name: github-ci
description: 初始化、检查或升级 GitHub Actions；支持共享单 ci.yml 或独立 Verify、Config、Deploy 三工作流，并通过 config-sync manifest 将 GitHub Environment 配置发布到 Cloudflare 或其他目标。基础工作流不依赖其他 Skill；只有显式启用本地环境同步时才使用 github-env-sync。
---

从目标仓库根目录运行。S 为此 Skill 所在目录。先读已有工作流、分支映射、锁文件、package.json、部署脚本和 git config --get core.hooksPath，核对 origin。保留项目自定义步骤和手动发布策略。检查请求只做预览。不要将密钥写入模板、日志或生成文件。

## 强制约束（MUST）

以下约束高于项目自定义约定，任何使用本 Skill 的项目不得覆盖、规避或绕过：

- 由本 Skill 生成或管理的文件（`.github/workflows/ci.yml`、`verify.yml`、`config.yml`、`deploy.yml`、`.githooks/**`、`.github/github-ci/**`、`.github/env-sync.json`）归 Skill 托管。项目禁止手工修改、局部复制模板、手工合并或用其他脚本改写；项目缺少 CI 能力时，必须先在本 Skill 的模板、生成器和测试中实现，再通过 `scripts/init.py` 重新生成；项目参数变化或升级时，使用 `init.py --upgrade` 预览并确认后更新托管文件。
- 任何写入前必须先运行不带 `--apply` 的预览并取得用户明确确认，之后才可加 `--apply`；不得跳过预览、伪造确认或自行覆盖已有文件。
- 生成器报告 existing file、drift 或 conflict 时立即停止并报告；不得删除、重命名或覆盖已有文件绕过，必须先运行 `--upgrade` 预览、取得明确确认，再执行 `--upgrade --apply`。
- 禁止使用 `git push --no-verify`、删除或禁用 `.githooks`、手写替代 hook 来跳过环境同步或推送检查。Hook 故障必须通过最新 `--env-sync` 生成文件和 `.githooks/install` 修复后重试。
- 项目特定 build/deploy/review 逻辑只能放在 Skill 明确支持的 `package.json` scripts（`ci:verify`、`ci:deploy`、`ci:config`、`ci:review`）或 `.github/config-sync.json` 中，不得通过修改标准 workflow 实现。

## 执行效率

能用本 Skill 或项目现有 shell/Python 脚本完成的工作，不交给对话逐步推理。

- 用 `rg`、`git status --short`、`git diff --stat` 和 Python 标准库做定向检查，只返回计数、路径、布尔结果、必要字段和首个错误。不要读取无关文件或完整日志。
- 生成与改写优先运行 `scripts/init.py`、模板或项目脚本；执行者只选择参数、审核必要差异并核验退出状态，不手工复写大段 YAML、JSON 或重复逻辑。
- 长输出先按失败步骤和最小上下文筛选。只有非敏感内容才可写入临时摘要；禁止保存或回显密钥、Token 和原始配置值。
- 能用一条已验证脚本或命令完成的操作，不拆成多轮读取和推理。最终只报告结论、改动文件、校验结果和失败摘要。

## 模式选择（先确认）

工作流有两种互斥模式，执行前必须明确，不能根据“新项目”或仓库规模自行猜测：

- `--shared`：只生成一个 `.github/workflows/ci.yml`，`verify` 调用固定的 `HelmAIlabs/github-ci` 共享工作流；加 `--deploy` 时在同一文件增加项目 `ci:deploy` 部署 job。
- `--workflows`：生成独立的 `.github/workflows/verify.yml`、`config.yml`、`deploy.yml`，不依赖跨仓库工作流。

用户只说裸 `$github-ci`、未给模式或无法从明确仓库约定判断时，先问一次：

1. 使用共享单工作流（`--shared`）
2. 使用独立三工作流（`--workflows`）

确认后可用原参数或等价的 `--mode shared|workflows`。不要反问已经明确给出的模式；已有项目约定的明确模式可直接沿用并在结果中说明。

## 共享单工作流模式（--shared）

在目标仓库根目录运行 `python3 "$S/scripts/init.py" --shared` 预览，按请求追加 `--apply`。只有一个 .github/workflows/ci.yml。也可把生成的文件直接放进基础项目模板，所有账号共用同一份，无需替换仓库名。模板项目需要唯一的 npm、pnpm 或 Yarn 锁文件和 build 或 build:ci。组织需允许调用 HelmAIlabs/github-ci 及所用官方 Actions。PR、main 推送和手动触发均验证，不传递部署密钥。

需要部署时使用 `--shared --deploy`。有 config-sync manifest 时由 manifest 路由字段并自动安装通用发布器；旧项目继续用 `--require APP_ORIGIN --require CLOUDFLARE_API_TOKEN` 和 `ci:deploy`。部署前必须验证成功。生产默认只允许 main 手动发布，`--staging dev_ci` 开启 dev_ci 推送到 staging，只有明确授权才加 `--auto-prod`。已有工作流先用 `--upgrade` 预览比较，确认后更新，不直接并行启用。

共享引用固定到审核过的提交。升级时审核公开仓库差异，更新 scripts/init.py 中 VERIFY_REF 和调用项目中的 SHA；项目侧托管文件变化使用 `--upgrade` 先预览、确认后写入。可用 Dependabot 的 github-actions 更新自动提 PR。不要传递 secrets: inherit。

## 独立工作流

使用 python3 "$S/scripts/init.py" --workflows --require APP_ORIGIN --require CLOUDFLARE_API_TOKEN 预览。根据项目替换并重复 --require。需要测试环境自动发布时指定 --staging dev_ci 或实际分支名。仅已授权生产自动发布时加 --auto-prod。默认 Node 24，可用 --node 指定。主分支为 main。检查完成后按请求加 --apply 写入。无公共仓库或跨仓库运行依赖。

需要让项目名成为唯一参数时，可用 `bash "$S/scripts/init-project.sh" <项目名或路径>`：自动定位 `~/Codex/<项目名>` 或当前目录，默认按 `--workflows --parallel-verify --staging dev_ci` 预览，在终端中确认后写入；非交互环境只输出预览，不得跳过确认。也可在项目名后追加 `init.py` 参数覆盖默认值。

提交并合并到 `dev_ci`/`main` 时优先用 `bash "$S/scripts/commit-merge.sh" <项目名或路径> "<提交信息>"`：自动 `git add -A`、走正常 pre-commit/pre-push hooks、提交当前分支、依次合并目标分支并逐个推送。脚本禁止绕过 hooks，工作区无改动时只执行合并和推送；目标列表可用 `GITHUB_CI_MERGE_TARGETS` 覆盖。

npm、pnpm、yarn 需唯一锁文件，后两者还需精确 packageManager。先核实构建、检查顺序及所需公开配置。以 `.env.github.example` 的独立分组 `# [variables]` 和 `# [secrets]` 声明字段，不含真实值。新项目优先在 `.github/config-sync.json` 声明 deploy target；旧项目可继续实现 package.json 的 `ci:deploy`。只向部署步骤传递 schema 字段。若存在多种流程，先用 `--upgrade` 预览比较并避免并行重复部署；不带 `--upgrade` 时生成器不会覆盖不同文件。Verify 的 checks/unit/build 只做离线检查。实际环境访问需在授权仓库验证。

- `--code-review` 当前只做本地提交前门禁：生成 `.githooks/pre-commit`、`.githooks/install` 与默认审查器 `.githooks/lib/review.py`。提交前设置 `REVIEW_MODE=staged`：默认审查器调用本机已登录的 Codex CLI 审查暂存区 diff（默认通过 `REVIEW_EXCLUDE_PATHS` 排除 vendored `.githooks/lib/env-sync`，可用冒号分隔覆盖），返回结构化 findings，把报告写入 `docs/reviews/code-review-<timestamp>.md`（可用 `CODE_REVIEW_REPORT_DIR` 覆盖目录），并在存在必须修复的 bug 时以非零退出码阻止 commit。安装 hook 运行 `.githooks/install`。后续再按需扩展为 CI review job，当前不转发 review secret、不生成 CI review job。

## 配置驱动部署

存在 `.github/config-sync.json` 时，生成器自动识别 `targets.deploy`，把 `assets/deploy.py` 与同版本 vendoring 的 `assets/config_contract.py` 固定复制到 `.github/github-ci/`，Deploy 不再要求项目维护 `ci:deploy`。发布脚本只读取 GitHub Actions 注入的 `vars.*` / `secrets.*`，运行时不导入或调用 `github-env-sync`：

```json
{
  "version": 1,
  "source": ".env.github.example",
  "targets": {
    "github": {"type": "github-environment", "environments": {"staging": ".env.github.staging.local", "prod": ".env.github.prod.local"}},
    "deploy": {
      "type": "cloudflare-worker",
      "include": ["*"],
      "exclude": ["DEPLOY_ONLY_FIELD"],
      "build": ["VITE_*", "PUBLIC_*"],
      "runtimeSecrets": ["APP_*", "STRIPE_*"],
      "deploy": ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"],
      "commands": {
        "build": ["pnpm", "run", "build:ci"],
        "deploy": ["cf", "deploy", "--prebuilt", "--provision=false", "--secrets-file", "{runtime_secrets_file}"]
      }
    }
  },
  "validators": [
    {"match": "*_URL", "type": "httpsUrl"},
    {"match": "APP_SECRET", "type": "minLength", "value": 32, "required": true}
  ]
}
```

- 每个纳入 deploy 的字段必须被 `build`、`runtimeSecrets`、`deploy` 或 healthcheck URL 路由；漏配在构建或写入前失败。`build` 只进入构建进程，`runtimeSecrets` 写入权限为 0600 的临时 JSON，`deploy` 只进入部署进程。
- `{runtime_secrets_file}` 必须出现在 deploy 命令中；代码不包含任何项目字段名。`command` 和 `cloudflare-worker` 使用同一通用 provider 接口；新平台只增加 adapter，不修改项目配置格式。
- 通用校验器与 `github-env-sync` 一致：`required`、`minLength`、`maxLength`、`pattern`、`prefix`、`suffix`、`httpsUrl`、`enum`。`value` 可按 staging/prod 配置；错误不回显配置值。
- 预览默认不执行命令；Deploy 传入 `--apply` 才执行 build、deploy 和可选 healthcheck。健康检查可配置 `urlEnv`、`path`、`attempts`、`delaySeconds`、`expectedStatus`。

独立 Verify 只选择一个完整检查入口，优先级为：

1. `scripts["ci:verify"]`：项目显式声明的完整 CI 验证命令，生成器只运行它；
2. `scripts["check"]`：视为完整验证入口，只运行它，不再重复 lint、test、typecheck 或 build；
3. 两者都不存在时，才组合存在的 `lint`、`locale:check`、`typecheck`、`test`，最后运行 `build:ci` 或 `build`。

若约定 `check` 并不覆盖完整验证，项目应显式提供 `ci:verify`，不要依赖生成器猜测脚本内部依赖。

- 用 `--verify-script <name>` 可显式指定完整验证脚本，适合 `check` 混入本地 E2E/Playwright 或需要指定专用入口的项目。
- `--parallel-verify`（仅 `--workflows`）不采用 `ci:verify`/`check`，而是按存在的原子脚本拆成并行 `checks`（lint、locale:check、typecheck）、`unit`（test）和 `build`（build:ci/build）job。它缩短墙钟时间，但会增加 runner 用量，按仓库套餐取舍。
- 独立工作流的 Config reusable workflow 会自动声明并接收 `required` secrets；Config 与环境检查可和 Verify 并行启动。

## 网站与 SEO Onsite

github-ci 默认不生成 SEO 监控 workflow。已接入中央 SEO Onsite 的网站仍在平台后台或经授权 MCP 登记，不向业务仓库添加 cron、旧版 site-monitor 流程或 Google 凭据；平台负责资源匹配、每日采集和报告。网站侧先准备正式 HTTPS 域名、已向 Google 发送数据的 GA4 媒体资源及衡量 ID、已验证并授权的 GSC 资源，平台接入不会代办这些 Google 资源或修改埋点。需要发布通知时，只把平台提供的通知步骤接到现有生产 Deploy 的部署及验收成功之后，使用独立 SEO_RELEASE_TOKEN，不增加第二个 workflow。只有仍在维护未接入中央平台的旧式单站监控时，才按需增加一个可选 SEO workflow。

## 可选钩子

- 加 --changelog 生成 main 的 post-merge 和独立日志脚本。提交正文可写 Change、Impact、Verify、Deploy，格式为字段名加英文冒号。只提交日志，不推送。
- 仅明确启用同步时加 --env-sync。生成器查找已安装的 `github-env-sync`（相邻 Skill，或用 `GITHUB_ENV_SYNC_SKILL_DIR` 指定），把其 `scripts/sync.py` 和 `scripts/sync.sh` 固定复制到 `.githooks/lib/env-sync`；项目已有专用同步入口时仍保留其校验和写入路径，尤其是 Threadkeep。不要在本 Skill 中另写同步实现。
- 直接执行同步时运行 bash .githooks/lib/env-sync/sync.sh --repo OWNER/REPO --env staging --env-file .env.github.staging.local；默认只预览，明确授权写入后加 --apply。脚本自行完成校验、预检、逐项写入和回读，不读取或回显配置值。
- 将已有推送检查保留在 .githooks/project-checks，原安装步骤放入 project-install。确认自定义钩子参数和 stdin 可兼容，绝不覆盖其他 hooksPath。审核后执行 .githooks/install，记录本仓库映射快照。映射变更后重新核对并安装。环境同步发生在推送前，git push --dry-run 也可能实际写入；只读验证使用 bash .githooks/lib/env-sync/sync.sh --check-hook main。测试不使用真实写入。失败阻止推送，不能回滚已经同步的远端字段。
- 新克隆需安装钩子。网页合并不会调用本地钩子。升级时先用 `--upgrade` 预览比较，运行 actionlint、日志测试和项目原有测试，确认后写入。未经授权不提交、部署或同步生产配置。

## 本地回归测试

在仓库根目录运行 `npm test` 和 `npm run build:ci`。将 actionlint 加入 PATH 可同时校验生成的三组工作流。测试仅使用临时 Git 仓库，不向 GitHub 推送或写入环境。

已启用同步的 pre-push 在依赖缺失时会阻止推送。升级已有项目时，先用 `--upgrade` 预览生成差异，确认保留项目检查，再执行 `--upgrade --apply` 并重新运行 .githooks/install。

默认提交审查静默等待，每个差异块保留前后各 12 行上下文。可用 `CODE_REVIEW_TIMEOUT_SECONDS` 设置 Codex 执行时限（整数秒，默认 180，范围 1–3600）。超时会阻止提交，POSIX 系统同时终止该审查进程组。自定义 `ci:review` 自行管理超时。

独立工作流支持 `--strict-deploy` 强制手动部署也通过 Verify 和 Config，`--config-check` 在 Config 中调用只读 ci:config 并转发 schema 声明的可选密钥。用 `--auto-deploy-var AUTO_DEPLOY` 限制自动发布，`--verify-push dev_ci` 增加验证分支，重复 `--push-path` 限制推送路径。`--deploy-name` 指定部署任务显示名。

项目专用同步钩子使用 `--project-env-sync --staging dev_ci` 迁移已有 staging 映射，保留 main、环境文件与项目检查。禁止与 `--env-sync` 同时使用。

内置审查始终先运行。生成时已声明的项目 `ci:review` 作为附加检查，新增或移除该脚本需重新生成钩子。二进制内容需显式排除，`REVIEW_EXCLUDE_PATHS` 接受冒号分隔的文件和目录路径。

需要延续原有分支部署并发组时，用 `--concurrency-prefix cloudflare-deploy` 保持旧任务与新任务互斥。已有 develop/main 合并助手迁移可在升级时追加 `--migrate-merge-branch --verify-push dev_ci`。
