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
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "skills/github-ci/scripts/init.py"
SYNC_SH = ROOT / "skills/github-ci/assets/env-sync/sync.sh"
spec = importlib.util.spec_from_file_location(
    "github_ci_env_sync", SYNC_SH.with_name("sync.py")
)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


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
            ["sync.py", "sync.sh"],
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
            self.assertIn(manager + " run ci:deploy", deploy)
            self.assertEqual("  push:" in deploy, bool(options))
            self.assertNotIn(
                "secrets.", (folder / "verify.yml").read_text()
            )
            if shutil.which("actionlint"):
                self.command("actionlint", *folder.glob("*.yml"))
            shutil.rmtree(folder)
            (self.root / lock).unlink()

    def test_manifest_uses_shared_default(self):
        manifest = (
            ROOT / "skills/github-ci/agents/openai.yaml"
        ).read_text()
        self.assertIn("默认生成共享 ci.yml", manifest)
        self.assertIn("仅在明确要求时", manifest)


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
