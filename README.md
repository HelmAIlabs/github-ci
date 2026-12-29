# Shared Node verification

Call this workflow from a project with one npm, pnpm or Yarn lockfile at the root.
Pin pnpm or Yarn in packageManager. The workflow runs available lint, locale:check,
typecheck, check and test scripts, followed by build:ci or build.
It requires read access to the caller's contents. Pass no deployment secrets.

Replace FULL_COMMIT_SHA with the reviewed 40-character commit ID.

```yaml
name: CI
on: [pull_request, push, workflow_dispatch]
permissions:
  contents: read
jobs:
  verify:
    uses: HelmAIlabs/github-ci-workflows/.github/workflows/verify.yml@FULL_COMMIT_SHA
    with:
      node: 24
```
