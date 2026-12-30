"""Offline branch-mapping and hook-runner tests."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SYNC = str(Path(__file__).with_name("sync.sh").resolve())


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

    def run_hook(self, *branches, ok=True, url="git@github.com:demo/app.git"):
        refs = "".join(
            f"refs/heads/{branch} {'1' * 40} refs/heads/{branch} {'0' * 40}\n"
            for branch in branches
        )
        snapshot = json.dumps(
            self.config, sort_keys=True, separators=(",", ":")
        )
        return self.call(
            "bash", SYNC, "--run", snapshot, "origin", url, stdin=refs, ok=ok
        )

    def test_destination_and_deletion(self):
        self.run_hook("topic")
        self.assertEqual(self.log.read_text(), "")
        self.run_hook("dev_ci")
        self.assertEqual(self.log.read_text(), "staging\n")
        self.run_hook("main")
        self.call(
            "bash",
            SYNC,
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
        self.call("bash", SYNC, "--check-hook", "dev_ci")
        self.assertEqual(self.log.read_text(), "")

    def test_failed_readback_blocks_push(self):
        self.env["FAIL_READBACK"] = "1"
        self.run_hook("main", ok=False)
        self.assertEqual(self.log.read_text(), "prod\n")

    def test_invalid_or_mixed(self):
        self.run_hook("dev_ci", "main", ok=False)
        (self.root / ".env.github.prod.local").unlink()
        self.run_hook("main", ok=False)
        self.run_hook("dev_ci", ok=False, url="git@github.com:other/app.git")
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
