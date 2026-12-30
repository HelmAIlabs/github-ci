"""Install a repository-local hook or run branch-scoped environment sync."""
import json
from pathlib import Path
import re
import subprocess
import sys

CONFIG = Path(".github/env-sync.json")
HERE = Path(__file__).resolve()
KEY = re.compile(r"[A-Z_][A-Z0-9_]*")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(*args):
    return subprocess.run(
        ["git", *args],
        check=True,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    ).stdout.strip()


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate configuration property")
    return result


def config():
    require(
        CONFIG.is_file()
        and not CONFIG.is_symlink()
        and not CONFIG.parent.is_symlink(),
        "Missing or unsafe .github/env-sync.json",
    )
    data = json.loads(
        CONFIG.read_text(encoding="utf-8"),
        object_pairs_hook=unique,
    )
    allowed = {
        "enabled",
        "repo",
        "schema",
        "require",
        "https",
        "minLength",
        "branches",
    }
    require(
        isinstance(data, dict)
        and set(data) <= allowed
        and type(data["enabled"]) is bool,
        "Invalid hook configuration",
    )
    require(
        re.fullmatch(r"[\w.-]+/[\w.-]+", data["repo"], re.ASCII),
        "Invalid repo",
    )
    require(
        data.get("schema", ".env.github.example")
        == ".env.github.example",
        "Invalid schema path",
    )
    for field in ("require", "https"):
        keys = data.get(field, [])
        require(
            isinstance(keys, list)
            and all(KEY.fullmatch(key) for key in keys),
            "Invalid field list",
        )
    for key, size in data.get("minLength", {}).items():
        require(
            KEY.fullmatch(key)
            and type(size) is int
            and 0 < size <= 49152,
            "Invalid length rule",
        )
    branches = data["branches"]
    require(isinstance(branches, dict) and branches, "Missing branch mappings")
    for branch, rule in branches.items():
        require(not branch.startswith("-"), "Invalid branch")
        git("check-ref-format", "refs/heads/" + branch)
        environment = rule["environment"]
        require(
            set(rule) == {"environment", "envFile"}
            and re.fullmatch(r"[A-Za-z0-9_][\w.-]*", environment)
            and environment != "production"
            and rule["envFile"]
            == f".env.github.{environment}.local",
            "Invalid environment or filename",
        )
    return data


def verify_url(repo, url):
    allowed = {
        prefix + repo + suffix
        for prefix in (
            "git@github.com:",
            "ssh://git@github.com/",
            "https://github.com/",
        )
        for suffix in ("", ".git")
    }
    require(url in allowed, "Push URL does not match the configured repository")


def sync(data, branch, write):
    rule = data["branches"][branch]
    path = rule["envFile"]
    require(
        not git("ls-files", "--", path)
        and git("check-ignore", "--", path) == path,
        "The environment file must be ignored and untracked",
    )
    require(
        Path(path).is_file() and not Path(path).is_symlink(),
        "Missing or unsafe " + path,
    )
    command = [
        sys.executable,
        "-I",
        "-B",
        str(HERE.with_name("sync.py")),
        "--repo",
        data["repo"],
        "--env",
        rule["environment"],
        "--env-file",
        path,
        "--apply" if write else "--check-remote",
    ]
    if "schema" in data:
        command.extend(["--schema", data["schema"]])
    for field in ("require", "https"):
        for key in data.get(field, []):
            command.extend(["--" + field, key])
    for key, size in data.get("minLength", {}).items():
        command.extend(["--min-length", f"{key}={size}"])
    sys.exit(
        subprocess.run(command, stdin=subprocess.DEVNULL).returncode
    )


def run(data, url):
    if not data["enabled"]:
        return
    selected = set()
    for line in sys.stdin:
        _, object_id, ref, _ = line.split()
        if set(object_id) == {"0"} or not ref.startswith("refs/heads/"):
            continue
        branch = ref[len("refs/heads/") :]
        if branch in data["branches"]:
            selected.add(branch)
    if not selected:
        return
    require(
        len(selected) == 1,
        "Push mapped branches separately to avoid partial cross-environment updates",
    )
    verify_url(data["repo"], url)
    require(
        config() == data,
        "Mapping changed or missing; review it and reinstall the hook",
    )
    sync(data, selected.pop(), True)


if __name__ == "__main__":
    try:
        arguments = sys.argv[1:]
        if len(arguments) == 2 and arguments[0] == "--check-hook":
            data = config()
            verify_url(
                data["repo"],
                git("remote", "get-url", "--push", "origin"),
            )
            require(arguments[1] in data["branches"], "Unmapped branch")
            sync(data, arguments[1], False)
        elif len(arguments) == 4 and arguments[0] == "--run":
            run(json.loads(arguments[1]), arguments[3])
        else:
            sys.exit("Usage: sync.sh --check-hook BRANCH")
    except json.JSONDecodeError:
        sys.exit("Invalid JSON configuration")
    except ValueError as error:
        sys.exit(str(error))
    except (KeyError, AttributeError, TypeError, OSError, subprocess.CalledProcessError):
        sys.exit("Check repository, ignored environment file and hook configuration")
