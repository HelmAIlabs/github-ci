"""Offline generator, environment sync and Git hook regression tests."""
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "skills/github-ci/scripts/init.py"
INIT_PROJECT = ROOT / "skills/github-ci/scripts/init-project.sh"
DEPLOY = ROOT / "skills/github-ci/assets/deploy.py"
deploy_spec = importlib.util.spec_from_file_location("github_ci_deploy", DEPLOY)
deploy = importlib.util.module_from_spec(deploy_spec)
deploy_spec.loader.exec_module(deploy)


def find_env_sync():
    override = os.environ.get("GITHUB_ENV_SYNC_SKILL_DIR")
    if override:
        candidates = [Path(override)]
    else:
        candidates = [
            ROOT.parent / "github-env-sync",
            Path.home() / ".agents/skills/github-env-sync",
            Path.home() / ".codex/skills/github-env-sync",
        ]
    for candidate in candidates:
        if (candidate / "scripts/sync.py").is_file():
            return candidate
    return None


ENV_SYNC_ROOT = find_env_sync()
ENV_SYNC_AVAILABLE = ENV_SYNC_ROOT is not None
if ENV_SYNC_AVAILABLE:
    SYNC_SH = ENV_SYNC_ROOT / "scripts/sync.sh"
    spec = importlib.util.spec_from_file_location(
        "github_ci_env_sync", ENV_SYNC_ROOT / "scripts/sync.py"
    )
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
else:
    SYNC_SH = None
    sync = None


class Generator(unittest.TestCase):
    def command(self, *args, success=True, stdin="", error=None):
        result = subprocess.run(
            args,
            input=stdin,
            cwd=self.root,
            capture_output=True,
            text=True,
            errors="replace",
            env=dict(
                os.environ,
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_CONFIG_NOSYSTEM="1",
            ),
        )
        self.assertEqual(
            result.returncode == 0,
            success,
            result.stdout + result.stderr,
        )
        if error:
            self.assertIn(error, result.stderr)
        return result.stdout

    def generate(self, *args, **kwargs):
        return self.command(sys.executable, INIT, *args, **kwargs)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.command("git", "init", "-b", "main")
        self.command("git", "config", "user.name", "Test")
        self.command("git", "config", "user.email", "test@example.org")
        self.command(
            "git",
            "remote",
            "add",
            "origin",
            "git@github.com:demo/app.git",
        )

    def test_standalone_deployment_controls(self):
        (self.root / "package-lock.json").touch()
        (self.root / ".env.github.example").write_text("# [secrets]\nTOKEN=\nOPTIONAL=\n")
        (self.root / "package.json").write_text(json.dumps({"scripts": {
            "build": "build", "ci:deploy": "publish", "ci:config": "validate"
        }}))
        args = ("--workflows", "--require", "TOKEN", "--staging", "dev_ci",
                "--verify-push", "develop", "--push-path", "server/**",
                "--strict-deploy", "--config-check", "--deploy-name", "release",
                "--concurrency-prefix", "cloudflare-deploy")
        self.generate(*args, "--auto-deploy-var", "x || true", success=False,
                      error="Invalid deployment variable")
        self.generate(*args, "--auto-deploy-var", "AUTO_DEPLOY", "--apply")
        workflows = self.root / ".github/workflows"
        verify, config, deploy = [(workflows / (name + ".yml")).read_text()
                                  for name in ("verify", "config", "deploy")]
        self.assertIn('branches: ["develop"]', verify)
        for text in (deploy, verify):
            self.assertIn('paths: ["server/**"]', text)
        self.assertIn("vars.AUTO_DEPLOY == 'true'", deploy)
        self.assertIn("name: release", deploy)
        self.assertIn("group: cloudflare-deploy-", deploy)
        self.assertIn("\nconcurrency:\n", deploy)
        self.assertIn("deployment: false", config)
        self.assertIn("workflow_dispatch' && needs.verify.result", deploy)
        self.assertIn("npm run ci:config", config)
        self.assertNotIn("ci:deploy", config)
        self.assertIn("OPTIONAL: { required: false }", config)
        self.assertNotIn("secrets.OPTIONAL", config.split("Validate configuration")[0])
        self.assertIn("secrets.OPTIONAL", config.split("Validate configuration")[1])
        self.assertNotIn("secrets.", verify)
        (self.root / ".githooks").mkdir()
        for name in ["merge.py", "merge_test.py"]:
            (self.root / ".githooks" / name).write_text('branch = "develop"  # development\n')
        migration = (*args, "--verify-push", "dev_ci", "--upgrade", "--migrate-merge-branch")
        self.generate(*migration, "--apply")
        for name in ["merge.py", "merge_test.py"]:
            self.assertEqual((self.root / ".githooks" / name).read_text(),
                             'branch = "dev_ci"  # development\n')

    def test_project_staging_migration(self):
        hooks = self.root / ".githooks"
        hooks.mkdir()
        for name in ("pre-push", "project-checks"):
            (hooks / name).write_text("original")
        path = self.root / ".github/env-sync.json"
        path.parent.mkdir()
        original = {"repo": "demo/app", "enabled": True, "branches": {
            name: {"environment": env, "envFile": f".env.github.{env}.local"}
            for name, env in (("main", "prod"), ("develop", "staging"))
        }}
        path.write_text(json.dumps(original))
        args = ("--project-env-sync", "--staging", "dev_ci", "--upgrade")
        self.generate(*args)
        self.assertEqual(json.loads(path.read_text()), original)
        self.generate(*args, "--apply")
        new = json.loads(path.read_text())
        self.assertEqual(new["branches"], {"main": original["branches"]["main"],
                                           "dev_ci": original["branches"]["develop"]})
        self.assertEqual((hooks / "pre-push").read_text(), "original")
        self.assertIn("Preview 0 files", self.generate(*args))

    def test_merge(self):
        self.generate("--changelog")
        self.assertFalse((self.root / ".githooks").exists())
        self.generate("--changelog", "--apply")
        self.assertIn("0 files", self.generate("--changelog", "--apply"))
        self.command(".githooks/install")
        self.command("git", "add", ".")
        self.command("git", "commit", "-m", "initial")
        log = self.root / "CHANGELOG.md"
        for index in range(3):
            branch = "topic" + str(index)
            self.command("git", "switch", "-c", branch)
            (self.root / "feature").write_text(branch)
            self.command("git", "add", "feature")
            self.command("git", "commit", "-m", "feat: " + branch)
            self.command("git", "switch", "main")
            if index == 2:
                log.write_text("local edits")
            self.command("git", "merge", "--ff-only", branch)
            if index == 2:
                self.assertEqual(log.read_text(), "local edits")
            else:
                self.assertEqual(
                    self.command(
                        "git", "diff", "--name-only", "HEAD~", "HEAD"
                    ).strip(),
                    "CHANGELOG.md",
                )
                self.assertEqual(
                    log.read_text().count("<!-- push:"), index + 1
                )
                self.assertIn("github.com/demo/app/", log.read_text())

    def test_conflict(self):
        hooks = self.root / ".githooks"
        hooks.mkdir()
        (hooks / "post-merge").write_text("custom")
        self.generate("--changelog", "--apply", success=False)
        self.assertEqual(list(hooks.iterdir()), [hooks / "post-merge"])

    def test_origin(self):
        self.command(
            "git",
            "remote",
            "set-url",
            "origin",
            "https://githubXcom/demo/app",
        )
        self.generate("--changelog", success=False)

    def test_mode_selection_and_help(self):
        help_text = self.generate("--help")
        self.assertIn("There is no implicit workflow mode", help_text)
        self.assertIn("--shared", help_text)
        self.assertIn("--workflows", help_text)
        self.assertIn("verify.yml", help_text)
        self.assertIn("config.yml", help_text)
        self.assertIn("deploy.yml", help_text)
        self.assertIn('scripts["ci:verify"]', help_text)
        self.generate(
            success=False,
            error="Select an explicit mode: --shared",
        )

        (self.root / "package-lock.json").touch()
        (self.root / "package.json").write_text(
            '{"scripts":{"build":"build"}}'
        )
        self.generate("--mode", "shared", "--apply")
        folder = self.root / ".github/workflows"
        self.assertEqual([path.name for path in folder.iterdir()], ["ci.yml"])

    def test_env_sync_requires_github_env_sync(self):
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        with patch.dict(
            os.environ,
            {
                "GITHUB_ENV_SYNC_SKILL_DIR": str(
                    self.root / "missing-github-env-sync"
                )
            },
        ):
            self.generate(
                "--env-sync",
                "--require",
                "TOKEN",
                success=False,
                error="--env-sync requires the github-env-sync Skill",
            )

    @unittest.skipUnless(
        ENV_SYNC_AVAILABLE, "github-env-sync Skill is not installed"
    )
    def test_manifest_contract_matches_upstream(self):
        self.assertEqual(
            (
                ROOT
                / "skills/github-ci/assets/config_contract.py"
            ).read_bytes(),
            (ENV_SYNC_ROOT / "scripts/config_contract.py").read_bytes(),
        )

    @unittest.skipUnless(
        ENV_SYNC_AVAILABLE, "github-env-sync Skill is not installed"
    )
    def test_mapping(self):
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        self.generate(
            "--env-sync",
            "--staging",
            "develop",
            "--require",
            "TOKEN",
            "--apply",
        )
        runtime = self.root / ".githooks/lib/env-sync"
        self.assertEqual(
            sorted(path.name for path in runtime.iterdir()),
            ["config_contract.py", "sync.py", "sync.sh"],
        )
        help_text = self.command(
            "bash", ".githooks/lib/env-sync/sync.sh", "--help"
        )
        self.assertIn("--check-remote", help_text)
        self.command(".githooks/install")
        path = self.root / ".github/env-sync.json"
        config = json.loads(path.read_text())
        config["enabled"] = False
        path.write_text(json.dumps(config))
        hook = [
            ".githooks/pre-push",
            "origin",
            "git@github.com:demo/app.git",
        ]
        refs = (
            "refs/heads/main "
            + "1" * 40
            + " refs/heads/main "
            + "0" * 40
            + "\n"
        )
        self.command(*hook, stdin=refs, success=False, error="Mapping changed")
        path.unlink()
        (runtime / "sync.py").unlink()
        self.command(*hook, stdin=refs, success=False)

    @unittest.skipUnless(
        ENV_SYNC_AVAILABLE, "github-env-sync Skill is not installed"
    )
    def test_mapping_uses_config_manifest(self):
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        (self.root / ".github").mkdir()
        (self.root / ".github/config-sync.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "source": ".env.github.example",
                    "targets": {
                        "github": {
                            "type": "github-environment",
                            "environments": {
                                "staging": ".env.github.staging.local",
                                "prod": ".env.github.prod.local",
                            },
                            "validators": [
                                {"match": "TOKEN", "type": "required"}
                            ],
                        }
                    },
                }
            )
        )
        self.generate(
            "--env-sync",
            "--staging",
            "develop",
            "--apply",
        )
        config = json.loads(
            (self.root / ".github/env-sync.json").read_text()
        )
        self.assertEqual(config["manifest"], ".github/config-sync.json")
        self.assertNotIn("schema", config)
        self.assertEqual(
            config["branches"]["develop"]["envFile"],
            ".env.github.staging.local",
        )
        self.assertEqual(
            config["branches"]["main"]["envFile"],
            ".env.github.prod.local",
        )
        self.assertEqual(config["require"], ["TOKEN"])
        self.command(".githooks/install")

    def test_secret_field_rejected(self):
        (self.root / "package-lock.json").touch()
        (self.root / "package.json").write_text(
            json.dumps(
                {"scripts": {"build": "build", "ci:deploy": "deploy"}}
            )
        )
        (self.root / ".env.github.example").write_text(
            "# [variables]\nAPI_TOKEN=\n"
        )
        self.generate(
            "--shared",
            "--deploy",
            "--require",
            "API_TOKEN",
            success=False,
            error="Secret-like field must use [secrets]",
        )
        self.assertFalse((self.root / ".github/workflows/ci.yml").exists())

    def test_shared(self):
        (self.root / "package-lock.json").touch()
        package = self.root / "package.json"
        package.write_text('{"scripts":{"build":"build"}}')
        self.generate("--shared", "--apply")
        path = self.root / ".github/workflows/ci.yml"
        self.assertRegex(path.read_text(), r"verify.yml@[0-9a-f]{40}")
        self.assertNotIn("deploy:", path.read_text())
        self.assertNotIn("secrets", path.read_text())
        path.unlink()
        package.write_text(
            '{"scripts":{"build":"build","ci:deploy":"deploy"}}'
        )
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        self.generate(
            "--shared",
            "--deploy",
            "--staging",
            "develop",
            "--require",
            "TOKEN",
            "--apply",
        )
        text = path.read_text()
        self.assertIn("needs: verify", text)
        self.assertIn("secrets.TOKEN", text)
        self.assertNotIn("inherit", text)
        self.assertIn(
            "github.event_name == 'push' && (github.ref == 'refs/heads/develop')",
            text,
        )
        if shutil.which("actionlint"):
            self.command("actionlint", path)
        (path.parent / "legacy.yaml").touch()
        self.generate(
            "--shared", success=False, error="Existing workflows"
        )

    def test_workflows(self):
        (self.root / ".env.github.example").write_text(
            "# [variables]\nAPP_ORIGIN=\n# [secrets]\nTOKEN=\n"
        )
        for manager, lock, options in [
            ("npm", "package-lock.json", []),
            ("pnpm", "pnpm-lock.yaml", ["--staging", "develop"]),
            ("yarn", "yarn.lock", ["--auto-prod"]),
        ]:
            (self.root / lock).touch()
            (self.root / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "build": "build",
                            "ci:deploy": "deploy",
                            "test": "test",
                        },
                        "packageManager": manager + "@4.0.0",
                    }
                )
            )
            self.generate(
                "--workflows",
                "--require",
                "TOKEN",
                "--apply",
                *options,
            )
            folder = self.root / ".github/workflows"
            deploy = (folder / "deploy.yml").read_text()
            config = (folder / "config.yml").read_text()
            self.assertIn(manager + " run ci:deploy", deploy)
            self.assertIn(
                "  workflow_call:\n    secrets:\n"
                "      TOKEN: { required: false }\n",
                config,
            )
            self.assertIn(
                "    secrets:\n      TOKEN: ${{ secrets.TOKEN }}",
                deploy,
            )
            self.assertIn(
                "  config:\n    if: github.event_name != 'push' || !github.event.deleted\n    uses: ./.github/workflows/config.yml",
                deploy,
            )
            self.assertEqual("  push:" in deploy, bool(options))
            self.assertNotIn(
                "secrets.", (folder / "verify.yml").read_text()
            )
            if shutil.which("actionlint"):
                self.command("actionlint", *folder.glob("*.yml"))
            shutil.rmtree(folder)
            (self.root / lock).unlink()

    def test_manifest_driven_deploy_workflow(self):
        (self.root / "package-lock.json").touch()
        (self.root / "package.json").write_text(
            json.dumps({"scripts": {"build": "build"}})
        )
        (self.root / ".env.github.example").write_text(
            "# [variables]\n"
            "PUBLIC_URL=\n"
            "DEPLOY_REGION=\n"
            "LOCAL_ONLY=\n"
            "EXCLUDED_REQUIRED=\n"
            "# [secrets]\n"
            "APP_SECRET=\n"
        )
        (self.root / ".github").mkdir()
        manifest = {
            "version": 1,
            "source": ".env.github.example",
            "targets": {
                "github": {
                    "type": "github-environment",
                    "environments": {
                        "staging": ".env.github.staging.local",
                        "prod": ".env.github.prod.local",
                    },
                },
                "deploy": {
                    "type": "cloudflare-worker",
                    "exclude": ["LOCAL_ONLY", "EXCLUDED_REQUIRED"],
                    "build": ["PUBLIC_*"],
                    "runtimeSecrets": ["APP_*"],
                    "deploy": ["DEPLOY_*"],
                    "commands": {
                        "build": ["pnpm", "run", "build"],
                        "deploy": [
                            "cf",
                            "deploy",
                            "--secrets-file",
                            "{runtime_secrets_file}",
                        ],
                    },
                },
            },
            "validators": [
                {
                    "match": "APP_SECRET",
                    "type": "required",
                },
                {
                    "match": "EXCLUDED_REQUIRED",
                    "type": "required",
                },
            ],
        }
        (self.root / ".github/config-sync.json").write_text(
            json.dumps(manifest)
        )
        self.generate("--workflows", "--apply")
        workflow = (
            self.root / ".github/workflows/deploy.yml"
        ).read_text()
        self.assertIn(
            "python3 .github/github-ci/deploy.py --manifest "
            ".github/config-sync.json --target deploy "
            '--environment "$DEPLOY_ENV" --apply',
            workflow,
        )
        self.assertIn("DEPLOY_ENV:", workflow)
        self.assertIn("APP_SECRET", workflow)
        self.assertTrue(
            (self.root / ".github/github-ci/deploy.py").is_file()
        )
        self.assertTrue(
            (self.root / ".github/github-ci/config_contract.py").is_file()
        )
        config = (
            self.root / ".github/workflows/config.yml"
        ).read_text()
        self.assertIn("for key in APP_SECRET; do", config)
        self.assertIn(
            "  workflow_call:\n    secrets:\n"
            "      APP_SECRET: { required: false }\n",
            config,
        )
        self.assertIn(
            "    secrets:\n      APP_SECRET: ${{ secrets.APP_SECRET }}",
            workflow,
        )
        self.assertNotRegex(
            config, r"for key in [^;]*EXCLUDED_REQUIRED"
        )

    def test_manifest_driven_shared_deploy(self):
        (self.root / "package-lock.json").touch()
        (self.root / "package.json").write_text(
            json.dumps({"scripts": {"build": "build"}})
        )
        (self.root / ".env.github.example").write_text(
            "# [variables]\nPUBLIC_URL=\nDEPLOY_REGION=\n"
        )
        (self.root / ".github").mkdir()
        (self.root / ".github/config-sync.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "source": ".env.github.example",
                    "targets": {
                        "github": {
                            "type": "github-environment",
                            "environments": {},
                        },
                        "deploy": {
                            "type": "command",
                            "build": ["PUBLIC_*"],
                            "runtimeSecrets": [],
                            "deploy": ["DEPLOY_*"],
                            "commands": {
                                "deploy": ["tool", "deploy"]
                            },
                        },
                    },
                }
            )
        )
        self.generate("--shared", "--deploy", "--apply")
        workflow = (
            self.root / ".github/workflows/ci.yml"
        ).read_text()
        self.assertIn("needs: verify", workflow)
        self.assertIn(
            "python3 .github/github-ci/deploy.py", workflow
        )
        self.assertTrue(
            (self.root / ".github/github-ci/deploy.py").is_file()
        )
        self.assertTrue(
            (self.root / ".github/github-ci/config_contract.py").is_file()
        )

    def test_verify_uses_single_complete_entry(self):
        (self.root / "package-lock.json").touch()
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        package = self.root / "package.json"
        folder = self.root / ".github/workflows"
        cases = [
            (
                "ci:verify has highest priority",
                {
                    "ci:verify": "verify",
                    "check": "check",
                    "lint": "lint",
                    "locale:check": "locale",
                    "typecheck": "types",
                    "test": "test",
                    "build:ci": "build",
                    "ci:deploy": "deploy",
                },
                ["ci:verify"],
                ["check", "lint", "locale:check", "typecheck", "test", "build:ci"],
            ),
            (
                "check is a complete verification entry",
                {
                    "check": "check",
                    "lint": "lint",
                    "locale:check": "locale",
                    "typecheck": "types",
                    "test": "test",
                    "build:ci": "build",
                    "ci:deploy": "deploy",
                },
                ["check"],
                ["ci:verify", "lint", "locale:check", "typecheck", "test", "build:ci"],
            ),
            (
                "atomic scripts are only a fallback",
                {
                    "lint": "lint",
                    "locale:check": "locale",
                    "typecheck": "types",
                    "test": "test",
                    "build:ci": "build",
                    "ci:deploy": "deploy",
                },
                ["lint", "locale:check", "typecheck", "test", "build:ci"],
                ["ci:verify", "check"],
            ),
        ]
        for name, scripts, expected, forbidden in cases:
            with self.subTest(name=name):
                package.write_text(json.dumps({"scripts": scripts}))
                self.generate(
                    "--workflows",
                    "--require",
                    "TOKEN",
                    "--apply",
                )
                verify = (folder / "verify.yml").read_text()
                for script in expected:
                    self.assertIn("- run: npm run " + script, verify)
                for script in forbidden:
                    self.assertNotIn("- run: npm run " + script, verify)
                shutil.rmtree(folder)

    def test_parallel_verify_uses_atomic_scripts(self):
        (self.root / "pnpm-lock.yaml").touch()
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "scripts": {
                        "check": "lint && test && e2e",
                        "lint": "lint",
                        "locale:check": "locale",
                        "typecheck": "types",
                        "test": "test",
                        "build:ci": "build",
                        "ci:deploy": "deploy",
                    },
                    "packageManager": "pnpm@10.30.3",
                }
            )
        )
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        self.generate(
            "--workflows",
            "--parallel-verify",
            "--require",
            "TOKEN",
            "--apply",
        )
        verify = (self.root / ".github/workflows/verify.yml").read_text()
        self.assertIn("  checks:\n", verify)
        self.assertIn("  unit:\n", verify)
        self.assertIn("  build:\n", verify)
        self.assertEqual(
            verify.count("pnpm install --frozen-lockfile"),
            3,
        )
        for script in ("lint", "locale:check", "typecheck", "test", "build:ci"):
            self.assertIn("- run: pnpm run " + script, verify)
        self.assertNotIn("pnpm run check", verify)
        if shutil.which("actionlint"):
            self.command(
                "actionlint",
                *(self.root / ".github/workflows").glob("*.yml"),
            )

    def test_verify_script_override(self):
        (self.root / "pnpm-lock.yaml").touch()
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "scripts": {
                        "check": "lint && test && e2e",
                        "lint": "lint",
                        "build": "build",
                        "ci:deploy": "deploy",
                    },
                    "packageManager": "pnpm@10.30.3",
                }
            )
        )
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        self.generate(
            "--workflows",
            "--verify-script",
            "lint",
            "--require",
            "TOKEN",
            "--apply",
        )
        verify = (self.root / ".github/workflows/verify.yml").read_text()
        self.assertIn("- run: pnpm run lint", verify)
        self.assertNotIn("pnpm run check", verify)
        self.assertNotIn("  checks:\n", verify)

    def test_init_project_wrapper_accepts_explicit_mode_without_bypass(self):
        (self.root / "pnpm-lock.yaml").touch()
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "scripts": {
                        "build": "build",
                        "ci:deploy": "deploy",
                    },
                    "packageManager": "pnpm@10.30.3",
                }
            )
        )
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        preview = self.command(
            "bash",
            str(INIT_PROJECT),
            str(self.root),
            "--workflows",
            "--require",
            "TOKEN",
        )
        self.assertIn("new .github/workflows/verify.yml", preview)
        self.assertFalse((self.root / ".github").exists())
        self.command(
            "bash",
            str(INIT_PROJECT),
            "--yes",
            str(self.root),
            "--workflows",
            "--require",
            "TOKEN",
            success=False,
            error="--yes is not supported",
        )
        self.assertFalse((self.root / ".github").exists())

    def test_managed_upgrade_previews_and_updates(self):
        (self.root / "pnpm-lock.yaml").touch()
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "scripts": {
                        "lint": "lint",
                        "test": "test",
                        "build:ci": "build",
                        "ci:deploy": "deploy",
                    },
                    "packageManager": "pnpm@10.30.3",
                }
            )
        )
        (self.root / ".env.github.example").write_text(
            "# [secrets]\nTOKEN=\n"
        )
        common = ("--workflows", "--require", "TOKEN")
        self.generate(*common, "--apply")
        verify = self.root / ".github/workflows/verify.yml"
        self.assertNotIn("  checks:\n", verify.read_text())
        self.generate(
            *common,
            "--parallel-verify",
            success=False,
            error="Managed files differ",
        )
        preview = self.generate(
            *common,
            "--parallel-verify",
            "--upgrade",
        )
        self.assertIn("update .github/workflows/verify.yml", preview)
        self.assertNotIn("  checks:\n", verify.read_text())
        self.generate(
            *common,
            "--parallel-verify",
            "--upgrade",
            "--apply",
        )
        self.assertIn("  checks:\n", verify.read_text())

    @unittest.skipUnless(os.name == "posix", "requires Unix file modes")
    def test_upgrade_repairs_hook_mode_without_changing_hard_links(self):
        self.generate("--code-review", "--apply")
        hook = self.root / ".githooks/pre-commit"
        original = hook.read_bytes()
        hook.chmod(0o644)
        backup = self.root / "backup"
        os.link(hook, backup)
        self.generate("--code-review", "--apply", success=False, error="Managed files differ")
        args = ("--code-review", "--upgrade")
        self.assertIn("update .githooks/pre-commit", self.generate(*args))
        self.assertFalse(hook.stat().st_mode & 0o100)
        self.generate(*args, "--apply")
        self.assertTrue(hook.stat().st_mode & 0o100)
        self.assertEqual(original, hook.read_bytes())
        self.assertFalse(backup.stat().st_mode & 0o100)
        self.assertIn("Preview 0 files", self.generate(*args))

    def test_code_review_generates_pre_commit_hook(self):
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "scripts": {"build": "build"},
                    "packageManager": "pnpm@10.30.3",
                }
            )
        )
        self.generate("--code-review", "--apply")
        self.assertFalse((self.root / ".github").exists())
        self.assertTrue((self.root / ".githooks/install").is_file())
        pre_commit = self.root / ".githooks/pre-commit"
        self.assertTrue(pre_commit.is_file())
        self.assertTrue(pre_commit.stat().st_mode & 0o111)
        self.assertIn("REVIEW_MODE=staged", pre_commit.read_text())
        self.assertIn('"${python[@]}" -I .githooks/lib/review.py', pre_commit.read_text())
        self.assertIn("python=(py -3)", pre_commit.read_text())
        self.assertNotIn("exec pnpm run ci:review", pre_commit.read_text())
        (self.root / "pnpm-lock.yaml").touch()
        (self.root / "package.json").write_text(json.dumps({"scripts": {"ci:review": "check"}}))
        self.generate("--code-review", "--upgrade", "--apply")
        hook = pre_commit.read_text()
        self.assertLess(hook.index(".githooks/lib/review.py"), hook.index("pnpm run ci:review"))
        review_script = self.root / ".githooks/lib/review.py"
        self.assertTrue(review_script.is_file())
        self.assertTrue(review_script.stat().st_mode & 0o111)

    @unittest.skipUnless(os.name == "posix", "requires process groups")
    def test_review_external_cancellation(self):
        import signal
        import time
        import fcntl
        review = ROOT / "skills/github-ci/assets/hooks/review.py"
        stub = (
            "import fcntl, time, pathlib; "
            "lock = open('lock', 'w'); fcntl.flock(lock, fcntl.LOCK_EX); "
            "pathlib.Path('ready').touch(); time.sleep(8)"
        )
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(sig=sig), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                script = (
                    f"import runpy,sys; runpy.run_path({str(review)!r})['run_review']"
                    f"([sys.executable, '-c', {stub!r}], '', '.', 15)"
                )
                with subprocess.Popen([sys.executable, "-c", script], cwd=root,
                                      start_new_session=True) as proc:
                    try:
                        deadline = time.monotonic() + 4
                        while not (root / "ready").exists():
                            self.assertLess(time.monotonic(), deadline)
                            time.sleep(0.02)
                        os.killpg(proc.pid, sig)
                        self.assertEqual(proc.wait(timeout=3), 128 + sig)
                        with (root / "lock").open() as lock:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    finally:
                        if proc.poll() is None:
                            proc.kill()

    @unittest.skipUnless(os.name == "posix", "requires process groups")
    def test_review_timeout_stops_descendants(self):
        (self.root / "staged.txt").write_text("review me")
        self.command("git", "add", "staged.txt")
        stub = self.root / "codex"
        import fcntl
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import fcntl, os, time\n"
            "if os.fork() == 0:\n"
            "    lock = open(os.environ['LOCK_FILE'], 'w')\n"
            "    fcntl.flock(lock, fcntl.LOCK_EX)\n"
            "time.sleep(10)\n"
        )
        lock_file = self.root / "child.lock"
        stub.chmod(0o755)
        result = subprocess.run(
            [sys.executable, str(ROOT / "skills/github-ci/assets/hooks/review.py")],
            cwd=self.root, text=True, capture_output=True, timeout=5,
            env=dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                     CODE_REVIEW_TIMEOUT_SECONDS="1", LOCK_FILE=str(lock_file)),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("timed out after 1s", result.stderr)
        self.assertNotIn("Running Codex", result.stdout)
        with lock_file.open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_unreadable_review_inputs_block_commit(self):
        self.generate("--code-review", "--apply")
        (self.root / "package.json").write_text("{")
        self.generate("--code-review", success=False, error="valid package.json")
        (self.root / "package.json").write_text("{}")
        (self.root / "asset").write_bytes(b"\x00example")
        self.command("git", "add", "asset")
        self.command(".githooks/pre-commit", success=False, error="binary changes")
        with patch.dict(os.environ, REVIEW_EXCLUDE_PATHS="asset"):
            self.command(".githooks/pre-commit")
        (self.root / "package.json").write_text(json.dumps({"scripts": {"ci:review": "true"}}))
        self.command(".githooks/pre-commit", success=False, error="binary changes")
        self.command("git", "add", "package.json")
        self.command(".githooks/pre-commit", success=False, error="binary changes")

    def test_review_rejects_private_env_before_codex(self):
        self.generate("--code-review", "--apply")
        for name in [".env", ".env.local", ".env.github.staging.local", ".env.github.prod.local",
                     ".dev.vars.staging", ".dev.vars.production", "private.pem"]:
            (self.root / name).write_text("fixture-only")
            self.command("git", "add", "-f", name)
            self.command(".githooks/pre-commit", success=False, error="unstage local configuration")
            self.command("git", "rm", "--cached", name)

    def test_private_deletion_is_not_sent_for_review(self):
        self.generate("--code-review", "--apply")
        (self.root / ".dev.vars.staging").write_text("fixture")
        self.command("git", "add", "-f", ".dev.vars.staging")
        self.command("git", "commit", "-m", "fixture")
        self.command("git", "rm", ".dev.vars.staging")
        with patch.dict(os.environ, GIT_LITERAL_PATHSPECS="1"):
            self.assertIn("no reviewable", self.command(".githooks/pre-commit"))
        (self.root / "moved.txt").write_text("fixture")
        self.command("git", "add", "moved.txt")
        self.command(".githooks/pre-commit", success=False, error="private deletions separately")

    def test_review_diff_ignores_text_conversion(self):
        import runpy
        review = runpy.run_path(str(ROOT / "skills/github-ci/assets/hooks/review.py"))
        (self.root / ".gitattributes").write_text("*.txt diff=custom\n")
        self.command("git", "config", "diff.custom.textconv", "false")
        (self.root / "example.txt").write_text("raw staged input\n")
        self.command("git", "add", "example.txt")
        self.assertIn("+raw staged input", review["staged_diff"](self.root, ["."]))

    def test_bundled_review_blocks_and_passes(self):
        (self.root / "staged.txt").write_text("BUG\n")
        self.command("git", "add", "staged.txt")
        bin_dir = self.root / "stub-bin"
        bin_dir.mkdir()
        codex = bin_dir / "codex"
        codex.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "out = args[args.index('-o') + 1]\n"
            "fail = os.environ.get('STUB_VERDICT') == 'fail'\n"
            "result = {\n"
            "  'verdict': 'fail' if fail else 'pass',\n"
            "  'summary': 'stub',\n"
            "  'findings': ([{'severity': 'high', 'file': 'staged.txt',\n"
            "                 'title': 'bug', 'detail': 'fix it'}] if fail else []),\n"
            "}\n"
            "open(out, 'w').write(json.dumps(result))\n"
        )
        codex.chmod(0o755)
        env = dict(
            os.environ,
            PATH=f"{bin_dir}:{os.environ['PATH']}",
            REVIEW_MODE="staged",
        )
        review = ROOT / "skills/github-ci/assets/hooks/review.py"
        passed = subprocess.run(
            [sys.executable, str(review)],
            cwd=self.root,
            env=dict(env, STUB_VERDICT="pass"),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        failed = subprocess.run(
            [sys.executable, str(review)],
            cwd=self.root,
            env=dict(env, STUB_VERDICT="fail"),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("blocking issues", failed.stderr)
        no_report = subprocess.run(
            [sys.executable, str(review)], cwd=self.root, text=True, capture_output=True,
            env=dict(env, STUB_VERDICT="pass", CODE_REVIEW_REPORT_DIR="staged.txt"),
        )
        self.assertNotEqual(no_report.returncode, 0)
        self.assertIn("unable to save review report", no_report.stderr)

    def test_manifest_requires_mode_confirmation(self):
        manifest = (
            ROOT / "skills/github-ci/agents/openai.yaml"
        ).read_text()
        self.assertIn("先确认", manifest)
        self.assertIn("共享单工作流", manifest)
        self.assertIn("独立 Verify", manifest)
        self.assertNotIn("默认生成共享", manifest)


class Github:
    def __init__(self):
        self.rows = {"variables": {}, "secrets": {}}
        self.fault = ""
        self.writes = []

    def __call__(self, command, path, *args, data=b""):
        if command != "api":
            key = args[0]
            self.writes.append(key)
            row = dict(name=key, updated_at="2026-01-02T00:00:00Z")
            if command == "variable":
                row["value"] = data.decode()
            self.rows[command + "s"][key] = row
            return []
        parts = path.split("?")[0].split("/")
        if len(parts) == 3:
            result = {
                "full_name": "wrong" if self.fault == "repo" else "demo/app"
            }
        elif len(parts) == 5:
            result = {"name": parts[-1], "id": 12}
        elif len(parts) == 6:
            group = parts[-1]
            rows = list(self.rows[group].values())
            if self.fault == "drift" and self.writes and group == "variables":
                rows = []
            result = [
                {
                    group: rows,
                    "total_count": len(rows)
                    + int(self.fault == "pagination"),
                }
            ]
        else:
            result = self.rows[parts[-2]][parts[-1]].copy()
            if self.fault == "value":
                result["value"] = "incorrect"
        return [json.dumps(result)]


class DeployManifestChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        old_cwd = os.getcwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.root)
        (self.root / ".github").mkdir()
        (self.root / ".env.github.example").write_text(
            "# [variables]\n"
            "PUBLIC_URL=\n"
            "DEPLOY_REGION=\n"
            "LOCAL_ONLY=\n"
            "# [secrets]\n"
            "APP_SECRET=\n"
        )
        self.manifest = {
            "version": 1,
            "source": ".env.github.example",
            "targets": {
                "github": {
                    "type": "github-environment",
                    "environments": {
                        "staging": ".env.github.staging.local"
                    },
                },
                "deploy": {
                    "type": "cloudflare-worker",
                    "exclude": ["LOCAL_ONLY"],
                    "build": ["PUBLIC_*"],
                    "runtimeSecrets": ["APP_*"],
                    "deploy": ["DEPLOY_*"],
                    "commands": {
                        "build": ["tool", "build"],
                        "deploy": [
                            "tool",
                            "deploy",
                            "--secrets-file",
                            "{runtime_secrets_file}",
                        ],
                    },
                },
            },
            "validators": [
                {
                    "match": "APP_SECRET",
                    "type": "minLength",
                    "value": 6,
                }
            ],
        }
        self.write_manifest()
        self.values = {
            "PUBLIC_URL": "https://example.test",
            "DEPLOY_REGION": "us-east",
            "LOCAL_ONLY": "ignored",
            "APP_SECRET": "abcdef",
        }

    def write_manifest(self):
        (self.root / ".github/config-sync.json").write_text(
            json.dumps(self.manifest)
        )

    def execute(self, *options, values=None, environment="staging"):
        argv = [
            "deploy.py",
            "--manifest",
            ".github/config-sync.json",
            "--environment",
            environment,
            *options,
        ]
        with (
            patch.dict(os.environ, values or self.values),
            patch.object(sys, "argv", argv),
            redirect_stdout(io.StringIO()) as output,
        ):
            deploy.main()
        return output.getvalue()

    def test_apply_routes_values_to_build_and_runtime_secrets(self):
        calls = []
        runtime = {}

        def fake_run(argv, env=None):
            calls.append((argv, env))
            if "--secrets-file" in argv:
                filename = argv[argv.index("--secrets-file") + 1]
                runtime.update(json.loads(Path(filename).read_text()))
            return SimpleNamespace(returncode=0)

        with patch.object(deploy.subprocess, "run", side_effect=fake_run):
            output = self.execute("--apply")
        self.assertEqual(len(calls), 2)
        build_env = calls[0][1]
        deploy_env = calls[1][1]
        self.assertEqual(build_env["PUBLIC_URL"], "https://example.test")
        self.assertNotIn("APP_SECRET", build_env)
        self.assertNotIn("DEPLOY_REGION", build_env)
        self.assertEqual(deploy_env["DEPLOY_REGION"], "us-east")
        self.assertNotIn("APP_SECRET", deploy_env)
        self.assertNotIn("PUBLIC_URL", deploy_env)
        self.assertEqual(runtime, {"APP_SECRET": "abcdef"})
        self.assertNotIn("abcdef", output)

    def test_preview_does_not_execute_commands(self):
        with patch.object(deploy.subprocess, "run") as run:
            output = self.execute()
        run.assert_not_called()
        self.assertIn("Preview only", output)

    def test_validator_blocks_before_commands(self):
        values = dict(self.values, APP_SECRET="abc")
        with patch.object(deploy.subprocess, "run") as run:
            with self.assertRaises(deploy.Invalid) as raised:
                self.execute("--apply", values=values)
        run.assert_not_called()
        self.assertNotIn("abc", str(raised.exception))

    def test_unrouted_field_is_rejected(self):
        values = dict(self.values, UNROUTED="value")
        (self.root / ".env.github.example").write_text(
            (self.root / ".env.github.example").read_text()
            + "# [variables]\nUNROUTED=\n"
        )
        with patch.object(deploy.subprocess, "run") as run:
            with self.assertRaises(deploy.Invalid):
                self.execute("--apply", values=values)
        run.assert_not_called()

    def test_runtime_secrets_require_file_placeholder(self):
        self.manifest["targets"]["deploy"]["commands"]["deploy"] = [
            "tool",
            "deploy",
        ]
        self.write_manifest()
        with self.assertRaises(deploy.Invalid):
            self.execute("--apply")

    def test_healthcheck_uses_cli_environment(self):
        self.manifest["targets"]["deploy"]["commands"]["healthcheck"] = {
            "urlEnv": "PUBLIC_URL",
            "path": "/health/{environment}",
            "attempts": 1,
        }
        self.write_manifest()
        values = dict(self.values, DEPLOY_ENV="wrong-environment")

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with (
            patch.object(
                deploy.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0),
            ),
            patch.object(
                deploy.urlrequest,
                "urlopen",
                return_value=Response(),
            ) as open_url,
        ):
            self.execute(
                "--apply",
                values=values,
                environment="prod",
            )
        self.assertEqual(
            open_url.call_args.args[0],
            "https://example.test/health/prod",
        )


@unittest.skipUnless(
    ENV_SYNC_AVAILABLE, "github-env-sync Skill is not installed"
)
class CloudflareInitChecks(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            repo="demo/app",
            env="staging",
            apply=False,
            init=True,
            confirm_init=None,
            confirm_prod=None,
        )
        self.plan = {
            "CLOUDFLARE_ACCOUNT_ID": ("secrets", "1" * 32),
            "CLOUDFLARE_API_TOKEN": ("secrets", "dummy"),
        }
        self.present = set()
        self.writes = []
        self.failure = None
        self.add_resource_names()

    def add_resource_names(self):
        for _, key in (
            ("D1", "CLOUDFLARE_D1_DATABASE_NAME"),
            ("KV", "CLOUDFLARE_KV_NAMESPACE_NAME"),
            ("R2", "R2_BUCKET_NAME"),
        ):
            self.plan[key] = ("variables", "demo-" + self.args.env)

    def api(self, account, token, path, body=None):
        resource = next(
            row
            for row in (
                ("D1", "CLOUDFLARE_D1_DATABASE_NAME", "d1/database", "name"),
                (
                    "KV",
                    "CLOUDFLARE_KV_NAMESPACE_NAME",
                    "storage/kv/namespaces",
                    "title",
                ),
                ("R2", "R2_BUCKET_NAME", "r2/buckets", "name"),
            )
            if path.startswith(row[2])
        )
        kind, key, _, field = resource
        result = {
            field: self.plan[key][1],
            "uuid": "12345678-1234-1234-1234-123456789abc",
            "id": "a" * 32,
        }
        if self.failure == "id" and not body:
            result["uuid"] = "12345678-1234-1234-1234-123456789def"
        if body:
            self.writes.append(kind)
            if kind == self.failure:
                raise TimeoutError
            self.present.add(kind)
            return {"result": result}
        if kind == "R2":
            return {"result": result} if kind in self.present else None
        rows = [result] if kind in self.present else []
        return {
            "result": rows,
            "result_info": {"page": 1, "total_count": len(rows)},
        }

    def execute(self):
        output = io.StringIO()
        with (
            patch.object(
                sync, "cloudflare_request", side_effect=self.api
            ),
            patch.object(sync, "gh", side_effect=Github()) as github,
            redirect_stdout(output),
        ):
            self.github = github
            sync.synchronize(self.args, self.plan)
        return output.getvalue()

    def preview(self):
        self.args.confirm_init = (
            self.execute().split("Confirmation: ")[1].split()[0]
        )
        self.assertEqual(self.writes, [])
        self.args.apply = True

    def test_skip(self):
        self.present.add("D1")
        self.preview()
        self.execute()
        self.assertEqual(self.writes, ["KV", "R2"])
        self.assertTrue(
            any("set" in call.args for call in self.github.call_args_list)
        )

    def test_drift(self):
        self.preview()
        self.present.add("KV")
        self.assertRaises(sync.Invalid, self.execute)
        self.assertFalse(self.writes)

    def test_reject_old_environment(self):
        self.args.env = "production"
        self.add_resource_names()
        self.assertRaises(sync.Invalid, self.execute)
        self.assertFalse(self.writes)

    def test_prod(self):
        self.args.env = "prod"
        self.assertRaises(sync.Invalid, self.execute)
        self.add_resource_names()
        self.preview()
        self.assertRaises(sync.Invalid, self.execute)
        self.assertFalse(self.writes)
        self.args.confirm_prod = "demo/app/prod"
        self.execute()
        self.assertEqual(len(self.writes), 3)

    def test_partial(self):
        self.failure = "KV"
        self.preview()
        self.assertRaises(sync.Invalid, self.execute)
        self.assertEqual(self.writes, ["D1", "KV"])
        self.assertFalse(
            any("set" in call.args for call in self.github.call_args_list)
        )

    def test_unconfirmed(self):
        self.args.apply = True
        self.assertRaises(sync.Invalid, self.execute)
        self.assertFalse(self.writes)

    def test_created_id_mismatch(self):
        self.preview()
        self.failure = "id"
        self.assertRaises(sync.Invalid, self.execute)
        self.assertEqual(self.writes, ["D1"])
        self.assertFalse(
            any("set" in call.args for call in self.github.call_args_list)
        )

    def test_incomplete(self):
        self.api = lambda *args: {
            "result": [],
            "result_info": {"page": 1, "total_count": 2},
        }
        self.assertRaises(sync.Invalid, self.execute)
        self.assertFalse(self.writes)


@unittest.skipUnless(
    ENV_SYNC_AVAILABLE, "github-env-sync Skill is not installed"
)
class EnvironmentChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / ".env.github.staging.local"
        self.text = (
            "# repo=demo/app\n"
            "# env=staging\n"
            "# [variables]\n"
            "LABEL=ok\n"
            "# [secrets]\n"
            "API_TOKEN=private-example\n"
        )
        self.remote = Github()

    def execute(self, *args):
        self.path.write_text(self.text)
        argv = [
            "sync",
            "--repo",
            "demo/app",
            "--env",
            "staging",
            "--env-file",
            str(self.path),
            *args,
        ]
        with (
            patch.object(sys, "argv", argv),
            patch.object(sync, "gh", side_effect=self.remote),
            redirect_stdout(io.StringIO()) as output,
        ):
            sync.sync_main()
        self.assertNotIn("private-example", output.getvalue())

    def test_roundtrip(self):
        self.execute("--apply")
        self.assertEqual(self.remote.writes, ["LABEL", "API_TOKEN"])

    def test_read_only(self):
        self.execute("--check-remote")
        self.assertFalse(self.remote.writes)

    def test_preflight(self):
        for fault in ("repo", "pagination"):
            self.remote.fault = fault
            self.assertRaises(sync.Invalid, self.execute, "--apply")
        self.assertFalse(self.remote.writes)

    def test_missing_lock(self):
        self.text = self.text.split("\n", 1)[1]
        self.assertRaises(sync.Invalid, self.execute, "--apply")
        self.assertFalse(self.remote.writes)

    def test_bad_url_or_mode(self):
        self.assertRaises(
            sync.Invalid, self.execute, "--apply", "--https", "MISSING"
        )
        self.assertRaises(
            sync.Invalid,
            self.execute,
            "--apply",
            "--stripe-mode",
            "live",
        )
        self.assertFalse(self.remote.writes)

    def test_wrong_value(self):
        self.remote.fault = "value"
        self.assertRaises(sync.Invalid, self.execute, "--apply")
        self.assertEqual(self.remote.writes, ["LABEL"])

    def test_stale_metadata(self):
        self.remote.rows["secrets"]["API_TOKEN"] = dict(
            name="API_TOKEN", updated_at="2026-01-02T00:00:00Z"
        )
        self.assertRaises(sync.Invalid, self.execute, "--apply")

    def test_final_drift(self):
        self.remote.fault = "drift"
        self.assertRaises(sync.Invalid, self.execute, "--apply")

    def test_minimum_length(self):
        self.assertRaises(
            sync.Invalid,
            self.execute,
            "--apply",
            "--min-length",
            "LABEL=8",
        )
        self.assertFalse(self.remote.writes)

    def test_secret_like_variable_rejected(self):
        self.text = (
            "# repo=demo/app\n"
            "# env=staging\n"
            "# [variables]\n"
            "API_TOKEN=private-example\n"
        )
        self.assertRaises(sync.Invalid, self.execute, "--apply")
        self.assertFalse(self.remote.writes)


@unittest.skipUnless(
    ENV_SYNC_AVAILABLE, "github-env-sync Skill is not installed"
)
class HookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.log = self.root / "writes"
        self.log.touch()
        self.env = {
            "HOME": str(self.root),
            "PATH": str(self.root) + ":" + os.environ["PATH"],
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.script(
            "gh",
            """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
home = Path.home()
if a[0] != 'api':
    env = a[-1]
    assert a[0:3] == ['variable', 'set', 'LABEL']
    with (home / 'writes').open('a') as f:
        print(env, file=f)
    sys.exit(0)
path = a[1].split('?')[0].split('/')
if len(path) == 3:
    result = {'full_name':'demo/app'}
elif len(path) == 5:
    result = {'name':path[4], 'id':12}
else:
    env = path[4]
    row = {'name':'LABEL','value':env}
    if len(path) == 7:
        result = {} if os.getenv('FAIL_READBACK') else row
    else:
        rows = [row] if path[5]=='variables' and env in (home/'writes').read_text().splitlines() else []
        result = [{'total_count':len(rows),path[5]:rows}]
print(json.dumps(result))
""",
        )
        self.call("git", "init", "-q", "-b", "topic")
        self.call(
            "git",
            "remote",
            "add",
            "origin",
            "git@github.com:demo/app.git",
        )
        (self.root / ".gitignore").write_text(".env.*.local\n")
        (self.root / ".github").mkdir()
        self.settings = self.root / ".github/env-sync.json"
        self.config = {
            "repo": "demo/app",
            "enabled": True,
            "branches": {},
            "minLength": {"LABEL": 4},
        }
        for branch, environment in (
            ("dev_ci", "staging"),
            ("main", "prod"),
        ):
            name = f".env.github.{environment}.local"
            self.config["branches"][branch] = {
                "environment": environment,
                "envFile": name,
            }
            (self.root / name).write_text(
                f"# repo=demo/app\n# env={environment}\n"
                f"# [variables]\nLABEL={environment}\n"
            )
        self.settings.write_text(json.dumps(self.config))

    def script(self, name, text):
        file = self.root / name
        file.write_text(text)
        file.chmod(0o755)

    def call(self, *args, stdin=None, ok=True):
        result = subprocess.run(
            args,
            input=stdin,
            env=self.env,
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip()

    def run_hook(
        self,
        *branches,
        ok=True,
        url="git@github.com:demo/app.git",
    ):
        refs = "".join(
            f"refs/heads/{branch} {'1' * 40} refs/heads/{branch} {'0' * 40}\n"
            for branch in branches
        )
        snapshot = json.dumps(
            self.config, sort_keys=True, separators=(",", ":")
        )
        return self.call(
            "bash",
            SYNC_SH,
            "--run",
            snapshot,
            "origin",
            url,
            stdin=refs,
            ok=ok,
        )

    def test_destination_and_deletion(self):
        self.run_hook("topic")
        self.assertEqual(self.log.read_text(), "")
        self.run_hook("dev_ci")
        self.assertEqual(self.log.read_text(), "staging\n")
        self.run_hook("main")
        self.call(
            "bash",
            SYNC_SH,
            "--run",
            json.dumps(self.config, sort_keys=True, separators=(",", ":")),
            "origin",
            "git@github.com:demo/app.git",
            stdin=(
                f"refs/heads/dev_ci {'0' * 40} refs/heads/dev_ci {'1' * 40}\n"
            ),
        )
        self.assertEqual(self.log.read_text(), "staging\nprod\n")

    def test_read_only(self):
        self.call("bash", SYNC_SH, "--check-hook", "dev_ci")
        self.assertEqual(self.log.read_text(), "")

    def test_failed_readback_blocks_push(self):
        self.env["FAIL_READBACK"] = "1"
        self.run_hook("main", ok=False)
        self.assertEqual(self.log.read_text(), "prod\n")

    def test_invalid_or_mixed(self):
        self.run_hook("dev_ci", "main", ok=False)
        (self.root / ".env.github.prod.local").unlink()
        self.run_hook("main", ok=False)
        self.run_hook(
            "dev_ci", ok=False, url="git@github.com:other/app.git"
        )
        self.assertEqual(self.log.read_text(), "")

    def test_config_drift_and_length(self):
        changed = json.loads(json.dumps(self.config))
        changed["minLength"]["LABEL"] = 12
        self.settings.write_text(json.dumps(changed))
        self.run_hook("dev_ci", ok=False)
        self.config = changed
        self.run_hook("dev_ci", ok=False)
        self.assertEqual(self.log.read_text(), "")


if __name__ == "__main__":
    unittest.main()
