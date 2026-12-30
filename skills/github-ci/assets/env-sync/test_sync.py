"""Offline environment-field validation and GitHub API round-trip tests."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import sync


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


class Checks(unittest.TestCase):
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
            sync.main()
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


if __name__ == "__main__":
    unittest.main()
