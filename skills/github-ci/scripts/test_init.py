"""Offline integration tests using disposable local Git repositories."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

INIT = Path(__file__).resolve().with_name("init.py")


class Generator(unittest.TestCase):
    def command(self, *args, success=True, stdin="", error=None):
        result = subprocess.run(args, input=stdin, cwd=self.root, capture_output=True, text=True, errors="replace",
                                env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                                         GIT_CONFIG_NOSYSTEM="1"))
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        if error:
            self.assertIn(error, result.stderr)
        return result.stdout

    def generate(self, *args, **kwargs):
        return self.command(sys.executable, INIT, *args, **kwargs)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.command("git", "init", "-b", "main")
        self.command("git", "config", "user.name", "Test")
        self.command("git", "config", "user.email", "test@example.org")
        self.command("git", "remote", "add", "origin", "git@github.com:demo/app.git")

    def test_merge(self):
        self.generate("--changelog")
        self.assertFalse((self.root / ".githooks").exists())
        self.generate("--changelog", "--apply")
        self.assertIn("0 files", self.generate("--changelog", "--apply"))
        self.command(".githooks/install")
        self.command("git", "add", ".")
        self.command("git", "commit", "-m", "initial")
        log = self.root / "CHANGELOG.md"
        for i in range(3):
            branch = "topic" + str(i)
            self.command("git", "switch", "-c", branch)
            (self.root / "feature").write_text(branch)
            self.command("git", "add", "feature")
            self.command("git", "commit", "-m", "feat: " + branch)
            self.command("git", "switch", "main")
            if i == 2:
                log.write_text("local edits")
            self.command("git", "merge", "--ff-only", branch)
            if i == 2:
                self.assertEqual(log.read_text(), "local edits")
            else:
                self.assertEqual(self.command("git", "diff", "--name-only", "HEAD~", "HEAD").strip(), "CHANGELOG.md")
                self.assertEqual(log.read_text().count("<!-- push:"), i + 1)
                self.assertIn("github.com/demo/app/", log.read_text())

    def test_conflict(self):
        hooks = self.root / ".githooks"
        hooks.mkdir()
        (hooks / "post-merge").write_text("custom")
        self.generate("--changelog", "--apply", success=False)
        self.assertEqual(list(hooks.iterdir()), [hooks / "post-merge"])

    def test_origin(self):
        self.command("git", "remote", "set-url", "origin", "https://githubXcom/demo/app")
        self.generate("--changelog", success=False)

    def test_mapping(self):
        (self.root / ".env.github.example").write_text("# [secrets]\nTOKEN=\n")
        self.generate("--env-sync", "--staging", "develop",
                      "--require", "TOKEN", "--apply")
        runtime = self.root / ".githooks/lib/env-sync"
        self.assertEqual(
            sorted(path.name for path in runtime.iterdir()),
            ["pre_push.py", "sync.py", "sync.sh"],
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
        hook = [".githooks/pre-push", "origin", "git@github.com:demo/app.git"]
        refs = "refs/heads/main " + "1"*40 + " refs/heads/main " + "0"*40 + "\n"
        self.command(*hook, stdin=refs, success=False, error="Mapping changed")
        path.unlink()
        (self.root / ".githooks/lib/env-sync/pre_push.py").unlink()
        self.command(*hook, stdin=refs, success=False)

    def test_shared(self):
        (self.root / "package-lock.json").touch()
        pkg = self.root / "package.json"
        pkg.write_text('{"scripts":{"build":"build"}}')
        self.generate("--shared", "--apply")
        path = self.root / ".github/workflows/ci.yml"
        self.assertRegex(path.read_text(), r"verify.yml@[0-9a-f]{40}")
        self.assertNotIn("deploy:", path.read_text())
        self.assertNotIn("secrets", path.read_text())
        path.unlink()
        pkg.write_text('{"scripts":{"build":"build","ci:deploy":"deploy"}}')
        (self.root / ".env.github.example").write_text("# [secrets]\nTOKEN=\n")
        self.generate("--shared", "--deploy", "--staging", "develop",
                      "--require", "TOKEN", "--apply")
        text = path.read_text()
        self.assertIn("needs: verify", text)
        self.assertIn("secrets.TOKEN", text)
        self.assertNotIn("inherit", text)
        self.assertIn("github.event_name == 'push' && (github.ref == 'refs/heads/develop')", text)
        if shutil.which("actionlint"):
            self.command("actionlint", path)
        (path.parent / "legacy.yaml").touch()
        self.generate("--shared", success=False, error="Existing workflows")

    def test_workflows(self):
        (self.root / ".env.github.example").write_text("# [variables]\nAPP_ORIGIN=\n# [secrets]\nTOKEN=\n")
        for pm, lock, options in [
            ("npm", "package-lock.json", []),
            ("pnpm", "pnpm-lock.yaml", ["--staging", "develop"]),
            ("yarn", "yarn.lock", ["--auto-prod"]),
        ]:
            (self.root / lock).touch()
            (self.root / "package.json").write_text(json.dumps({
                "scripts": {"build":"build", "ci:deploy":"deploy", "test":"test"},
                "packageManager": pm + "@4.0.0"}))
            self.generate("--workflows", "--require", "TOKEN", "--apply", *options)
            folder = self.root / ".github/workflows"
            deploy = (folder / "deploy.yml").read_text()
            self.assertIn(pm + " run ci:deploy", deploy)
            self.assertEqual("  push:" in deploy, bool(options))
            self.assertNotIn("secrets.", (folder / "verify.yml").read_text())
            if shutil.which("actionlint"):
                self.command("actionlint", *folder.glob("*.yml"))
            shutil.rmtree(folder)
            (self.root / lock).unlink()


if __name__ == "__main__":
    unittest.main()
