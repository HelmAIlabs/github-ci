# Shared Node verification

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

This repository's `Verify reusable workflow` job calls `verify.yml` itself
against npm, pnpm, Yarn Classic and Yarn Berry fixtures. The fixtures have no
dependencies and check the install, script discovery and build order through the
same reusable workflow used by callers.

This CI template does not install SEO monitoring. Sites connected to the central
SEO Onsite platform are registered there and need GA4/GSC resources and tracking
on the website; they do not add a second workflow, cron, or Google credentials to
the repository. Production release notification, when needed, is an optional
step after the existing Deploy succeeds.
