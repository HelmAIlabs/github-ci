---
name: github-ci
description: 初始化、检查或升级项目自有的 GitHub Actions Verify、Config、Deploy 模板、本地 Git 钩子、Changelog 和内置环境同步脚本。运行时不依赖第二个 Skill。
---

从目标仓库根目录运行。S 为此 Skill 所在目录。先读已有工作流、分支映射、锁文件、package.json、部署脚本和 git config --get core.hooksPath，核对 origin。保留项目自定义步骤和手动发布策略。检查请求只做预览。不要将密钥写入模板、日志或生成文件。

## 新项目默认使用共享验证

在目标仓库根目录运行 `python3 "$S/scripts/init.py" --shared` 预览，按请求追加 `--apply`。只有一个 .github/workflows/ci.yml。也可把生成的文件直接放进基础项目模板，所有账号共用同一份，无需替换仓库名。模板项目需要唯一的 npm、pnpm 或 Yarn 锁文件和 build 或 build:ci。组织需允许调用 HelmAIlabs/github-ci 及所用官方 Actions。PR、main 推送和手动触发均验证，不传递部署密钥。

需要部署时使用 `--shared --deploy --require APP_ORIGIN --require CLOUDFLARE_API_TOKEN`，按项目替换字段。部署前必须验证成功。生产默认只允许 main 手动发布，--staging develop 开启 develop 推送到 staging，只有明确授权才加 --auto-prod。部署步骤、环境与字段声明留在调用仓库。已有工作流先在临时副本生成并比较，不直接并行启用。

共享引用固定到审核过的提交。升级时审核公开仓库差异，更新 assets/shared.yml 和调用项目中的 SHA。可用 Dependabot 的 github-actions 更新自动提 PR。不要传递 secrets: inherit。

## 独立工作流

使用 python3 "$S/scripts/init.py" --workflows --require APP_ORIGIN --require CLOUDFLARE_API_TOKEN 预览。根据项目替换并重复 --require。需要测试环境自动发布时指定 --staging develop 或实际分支名。仅已授权生产自动发布时加 --auto-prod。默认 Node 24，可用 --node 指定。主分支为 main。检查完成后按请求加 --apply 写入。无公共仓库或跨仓库运行依赖。

npm、pnpm、yarn 需唯一锁文件，后两者还需精确 packageManager。先核实构建、检查顺序及所需公开配置。以 .env.github.example 的独立分组 # [variables] 和 # [secrets] 声明字段，不含真实值。按已有部署命令实现 package.json 的 ci:deploy，负责目标校验、构建、资源验证、迁移、发布、清理及健康检查。只向部署步骤传递所需字段。若存在特有流程或多种工作流，先在临时副本生成，再逐项合并差异，避免并行重复部署。生成器不会覆盖不同文件。Verify 只做离线检查。Config 和 Deploy 各自在实际作业绑定环境。手动 Deploy 直接部署，仍校验必填项。实际环境访问需在授权仓库验证。

## 网站与 SEO Onsite

github-ci 默认不生成 SEO 监控 workflow。已接入中央 SEO Onsite 的网站仍在平台后台或经授权 MCP 登记，不向业务仓库添加 cron、旧版 site-monitor 流程或 Google 凭据；平台负责资源匹配、每日采集和报告。网站侧先准备正式 HTTPS 域名、已向 Google 发送数据的 GA4 媒体资源及衡量 ID、已验证并授权的 GSC 资源，平台接入不会代办这些 Google 资源或修改埋点。需要发布通知时，只把平台提供的通知步骤接到现有生产 Deploy 的部署及验收成功之后，使用独立 SEO_RELEASE_TOKEN，不增加第二个 workflow。只有仍在维护未接入中央平台的旧式单站监控时，才按需增加一个可选 SEO workflow。

## 可选钩子

- 加 --changelog 生成 main 的 post-merge 和独立日志脚本。提交正文可写 Change、Impact、Verify、Deploy，格式为字段名加英文冒号。只提交日志，不推送。
- 仅明确启用同步时加 --env-sync，不再传入或查找另一个 Skill 目录。生成器内置 shell/Python 运行模块，把它复制到 .githooks/lib/env-sync；项目已有专用同步入口时仍保留其校验和写入路径，尤其是 Threadkeep。检查本地文件被 Git 忽略、分组、repo 和 env 标记、必填及 HTTPS 规则。
- 直接执行同步时运行 bash .githooks/lib/env-sync/sync.sh --repo OWNER/REPO --env staging --env-file .env.github.staging.local；默认只预览，明确授权写入后加 --apply。脚本自行完成校验、预检、逐项写入和回读，不读取或回显配置值。
- 将已有推送检查保留在 .githooks/project-checks，原安装步骤放入 project-install。确认自定义钩子参数和 stdin 可兼容，绝不覆盖其他 hooksPath。审核后执行 .githooks/install，记录本仓库映射快照。映射变更后重新核对并安装。环境同步发生在推送前，git push --dry-run 也可能实际写入；只读验证使用 bash .githooks/lib/env-sync/sync.sh --check-hook main。测试不使用真实写入。失败阻止推送，不能回滚已经同步的远端字段。
- 新克隆需安装钩子。网页合并不会调用本地钩子。升级时生成临时副本后比较，运行 actionlint、日志测试和项目原有测试。未经授权不提交、部署或同步生产配置。

## 本地回归测试

在 Skill 目录运行 `python3 scripts/test_init.py -v`、`python3 -m unittest discover -s assets/env-sync -p 'test_*.py'` 和 `node --test assets/hooks/changelog.test.mjs`。将 actionlint 加入 PATH 可同时校验三组工作流。测试仅使用临时 Git 仓库，不向 GitHub 推送或写入环境。

已启用同步的 pre-push 在依赖缺失时会阻止推送。升级已有项目时，先比较生成的文件，确认保留项目检查，再重新运行 .githooks/install。
