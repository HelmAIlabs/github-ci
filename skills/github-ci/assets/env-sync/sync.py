"""Plan, preflight and synchronize GitHub Actions environment fields."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

KEY = re.compile(r"[A-Z_][A-Z0-9_]*")
SENSITIVE = re.compile(
    r"(?:^|_)(?:SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|API_?KEY|ACCESS_KEY|"
    r"SIGNING_KEY|DATABASE_URL|CONNECTION_STRING|CREDENTIALS?)(?:_|$)"
)
TOKEN = re.compile(
    r"gh[pousr]_|github_pat_|[sr]k_(?:live|test)_|whsec_|"
    r"-----BEGIN .*PRIVATE KEY|://[^/\s]+:[^/\s]+@|Bearer\s+",
    re.I,
)


class Invalid(Exception):
    pass


def check(ok, message):
    if not ok:
        raise Invalid(message)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Invalid("Invalid arguments. See --help.")


def variable_looks_secret(key, value=""):
    return bool(SENSITIVE.search(key) or TOKEN.search(value))


def options():
    parser = Parser(allow_abbrev=False)
    for flag in ("repo", "env", "env-file"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--require", action="append", default=[], metavar="KEY")
    parser.add_argument("--min-length", action="append", default=[], metavar="KEY=N")
    parser.add_argument("--https", action="append", default=[], metavar="KEY")
    parser.add_argument("--stripe-mode", choices=("test", "live"))
    parser.add_argument("--names", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--check-remote", action="store_true")
    parser.add_argument("--schema", help="Grouped example file defining allowed keys")
    args = parser.parse_args()
    check(
        re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9-]*/[\w.][\w.-]*", args.repo, re.ASCII
        )
        and args.repo.split("/")[1] not in (".", ".."),
        "Invalid owner/repo",
    )
    check(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}", args.env),
        "Invalid environment",
    )
    for key in args.require + args.https:
        check(KEY.fullmatch(key), "Invalid rule key")
    return args


def entries(filename, args, schema=None):
    path = Path(filename)
    check(
        path.is_file() and not path.is_symlink(),
        "Expected a regular non-symlink file",
    )
    tag = re.fullmatch(r"\.env\.github\.(.+)\.local", path.name)
    check(not tag or tag[1] == args.env, "Filename and --env disagree")
    check(path.stat().st_size <= 2**20, "Input exceeds 1 MiB")
    group = None
    locks = set()
    result = {}
    for number, line in enumerate(
        path.read_text(encoding="utf-8-sig").split("\n"), 1
    ):
        where = f"line {number}: "
        check("\0" not in line, where + "NUL byte")
        if not line.strip():
            continue
        if line.lstrip().startswith("#"):
            comment = line.lstrip()[1:].strip()
            if comment.startswith("["):
                check(
                    comment in ("[variables]", "[secrets]"),
                    where + "invalid section",
                )
                group = comment[1:-1]
            elif re.match(r"(repo|env)\s*=", comment):
                field, expected = comment.split("=", 1)
                check(
                    field.strip() not in locks,
                    where + "duplicate target lock",
                )
                locks.add(field.strip())
                check(
                    expected.strip() == getattr(args, field.strip()),
                    where + "target mismatch",
                )
            elif re.search(
                r"^(?:\d+\. .* · )?GitHub (Variables|Secrets)\b", comment
            ):
                group = re.search(
                    r"^(?:\d+\. .* · )?GitHub (Variables|Secrets)\b", comment
                )[1].lower()
            elif re.match(r"(variables|secrets)\b", comment, re.I):
                raise Invalid(
                    where + "use # [variables] or # [secrets]"
                )
            continue
        key, separator, value = line.partition("=")
        check(
            separator and KEY.fullmatch(key) and not key.startswith("GITHUB_"),
            where + "invalid key or assignment",
        )
        check(key not in result, where + "duplicate key")
        kind = group
        if schema is not None:
            check(key in schema, where + "unknown key")
            kind = schema[key][0]
            check(
                group is None or group == kind,
                where + "section contradicts schema",
            )
        check(kind, where + "missing section")
        if value.startswith(("'", '"')):
            check(
                len(value) >= 2 and value.endswith(value[0]),
                where + "unclosed quote",
            )
            value = value[1:-1]
        check(len(value.encode()) <= 48 * 1024, where + "value exceeds 48 KiB")
        if value.strip():
            if kind == "variables":
                check(
                    not variable_looks_secret(key, value),
                    where + "possible secret in Variables",
                )
            if key in args.https:
                url = urlsplit(value)
                check(
                    url.scheme == "https"
                    and url.hostname
                    and url.username is None
                    and not re.search(r"\s", value)
                    and url.port != 0,
                    where + "invalid HTTPS URL",
                )
        result[key] = (kind, value)
    if (
        args.apply or args.check_remote
    ) and filename == args.env_file:
        check(
            locks == {"repo", "env"},
            "Remote access requires # repo=OWNER/REPO and # env=ENV in the local file",
        )
    return result


def gh(*args, data=b""):
    try:
        process = subprocess.run(
            ["gh", *args],
            input=data,
            capture_output=True,
            timeout=60,
            env=dict(
                os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1"
            ),
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Invalid("gh unavailable or timed out") from None
    check(
        process.returncode == 0,
        "gh failed, check login, target and permissions",
    )
    return process.stdout.decode().split("\n")


def read_api(path, pages=False):
    flags = ("--paginate", "--slurp") if pages else ()
    try:
        data = json.loads("\n".join(gh("api", path, *flags)))
    except (ValueError, UnicodeError):
        raise Invalid("Invalid GitHub response") from None
    check(
        isinstance(data, list if pages else dict),
        "Unexpected GitHub response",
    )
    return data


def timestamp(row):
    value = row.get("updated_at")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        raise Invalid("Invalid secret metadata") from None


def inventory(args, plan):
    repo = "repos/" + args.repo
    root = repo + "/environments/" + args.env
    check(
        read_api(repo).get("full_name") == args.repo,
        "Repository mismatch; use canonical owner/repo",
    )
    environment = read_api(root)
    check(
        environment.get("name") == args.env
        and type(environment.get("id")) is int
        and environment["id"] > 0,
        "Environment mismatch",
    )
    rows = {}
    for group in ("variables", "secrets"):
        pages = read_api(root + "/" + group + "?per_page=100", True)
        check(pages, "Missing GitHub inventory")
        total = None
        count = 0
        for page in pages:
            check(
                isinstance(page, dict)
                and type(page.get("total_count")) is int
                and isinstance(page.get(group), list),
                "Malformed inventory",
            )
            if total is None:
                total = page["total_count"]
            check(
                total == page["total_count"],
                "Inventory changed during pagination",
            )
            for row in page[group]:
                check(
                    isinstance(row, dict)
                    and isinstance(row.get("name"), str)
                    and KEY.fullmatch(row["name"]),
                    "Malformed remote field",
                )
                key = row["name"]
                check(key not in rows, "Duplicate or conflicting remote field")
                check(
                    key not in plan or plan[key][0] == group,
                    f"{key}: remote classification conflict",
                )
                if group == "secrets":
                    timestamp(row)
                else:
                    check(
                        isinstance(row.get("value"), str),
                        "Missing variable value",
                    )
                rows[key] = row
                count += 1
        check(count == total, "Incomplete GitHub inventory")
        additions = sum(
            kind == group and key not in rows
            for key, (kind, _) in plan.items()
        )
        check(
            count + additions <= 100,
            "Insufficient GitHub environment capacity",
        )
    return environment["id"], rows


def verify(key, pair, row, before):
    kind, value = pair
    check(row.get("name") == key, "Missing or mismatched remote field")
    if kind == "variables":
        check(row.get("value") == value, "Variable readback mismatch")
    else:
        updated = timestamp(row)
        check(
            before is None or updated > timestamp(before),
            "Secret update could not be confirmed",
        )


def synchronize(args, plan):
    root = f"repos/{args.repo}/environments/{args.env}"
    environment_id, before = inventory(args, plan)
    if not args.apply:
        print("Remote check only")
        return
    receipts = {}
    for index, (key, (kind, value)) in enumerate(plan.items()):
        try:
            gh(
                kind[:-1],
                "set",
                key,
                "--repo",
                args.repo,
                "--env",
                args.env,
                data=value.encode(),
            )
            row = read_api(f"{root}/{kind}/{key}")
            verify(key, plan[key], row, before.get(key))
            if kind == "secrets":
                receipts[key] = timestamp(row)
        except Invalid as error:
            raise Invalid(
                f"{index} verified, stopped at {key}. Current write uncertain. {error}"
            ) from None
    try:
        final_id, after = inventory(args, plan)
        check(
            final_id == environment_id,
            "Environment identity changed",
        )
        for key, pair in plan.items():
            verify(key, pair, after.get(key, {}), before.get(key))
            if key in receipts:
                check(
                    timestamp(after[key]) == receipts[key],
                    "Secret changed during sync",
                )
    except Invalid as error:
        raise Invalid(
            f"{len(plan)} individual checks passed; final verification failed. {error}"
        ) from None
    print(
        f"verified_variables={len(plan)-len(receipts)} "
        f"verified_secret_metadata={len(receipts)}"
    )


def sync_main():
    args = options()
    check(args.env != "production", "Invalid environment; use prod for production")
    schema = entries(args.schema, args) if args.schema else None
    if args.schema:
        check(
            not Path(args.schema).samefile(args.env_file),
            "Schema and input must differ",
        )
    fields = entries(args.env_file, args, schema)
    plan = {key: pair for key, pair in fields.items() if pair[1].strip()}
    check(
        len(plan) <= 200
        and all(
            sum(group == kind for group, _ in plan.values()) <= 100
            for kind in ("variables", "secrets")
        ),
        "Environment field limit exceeded",
    )
    for key in args.require + args.https:
        check(key in plan, "Missing required " + key)
    for rule in args.min_length:
        key, _, size = rule.partition("=")
        check(
            KEY.fullmatch(key)
            and re.fullmatch("[1-9][0-9]{0,4}", size),
            "Invalid length rule",
        )
        check(
            key in plan and len(plan[key][1].strip()) >= int(size),
            f"{key} must contain at least {size} characters",
        )
    if args.env in ("prod", "staging"):
        expected = "live" if args.env == "prod" else "test"
        check(
            not args.stripe_mode or args.stripe_mode == expected,
            "Stripe mode conflicts with environment",
        )
        args.stripe_mode = expected
    if args.stripe_mode and "STRIPE_SECRET_KEY" in plan:
        prefixes = (
            ("sk_live_", "rk_live_")
            if args.stripe_mode == "live"
            else ("sk_test_",)
        )
        key = plan["STRIPE_SECRET_KEY"][1]
        check(
            any(
                key.startswith(prefix) and key[len(prefix) :].strip()
                for prefix in prefixes
            ),
            "Expected Stripe key prefix " + " or ".join(prefixes),
        )
    check(plan, "No nonempty fields")
    public = sum(kind == "variables" for kind, _ in plan.values())
    print(
        f"{args.repo} / {args.env} variables={public} "
        f"secrets={len(plan)-public} skipped={len(fields)-len(plan)}",
        flush=True,
    )
    if args.names:
        for key, (kind, _) in plan.items():
            print(kind, key)
    check(
        not any(
            key.startswith(("VITE_", "NEXT_PUBLIC_", "PUBLIC_"))
            and SENSITIVE.search(key)
            for key in plan
        ),
        "Sensitive field uses a client-visible prefix",
    )
    if args.apply or args.check_remote:
        synchronize(args, plan)
    else:
        print("Preview only")


def require_hook(ok, message):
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


def unique_pairs(pairs):
    result = dict(pairs)
    require_hook(len(result) == len(pairs), "Duplicate configuration property")
    return result


def hook_config():
    config_path = Path(".github/env-sync.json")
    require_hook(
        config_path.is_file()
        and not config_path.is_symlink()
        and not config_path.parent.is_symlink(),
        "Missing or unsafe .github/env-sync.json",
    )
    data = json.loads(
        config_path.read_text(encoding="utf-8"),
        object_pairs_hook=unique_pairs,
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
    require_hook(
        isinstance(data, dict)
        and set(data) <= allowed
        and type(data["enabled"]) is bool,
        "Invalid hook configuration",
    )
    require_hook(
        re.fullmatch(r"[\w.-]+/[\w.-]+", data["repo"], re.ASCII),
        "Invalid repo",
    )
    require_hook(
        data.get("schema", ".env.github.example")
        == ".env.github.example",
        "Invalid schema path",
    )
    for field in ("require", "https"):
        keys = data.get(field, [])
        require_hook(
            isinstance(keys, list)
            and all(KEY.fullmatch(key) for key in keys),
            "Invalid field list",
        )
    for key, size in data.get("minLength", {}).items():
        require_hook(
            KEY.fullmatch(key)
            and type(size) is int
            and 0 < size <= 49152,
            "Invalid length rule",
        )
    branches = data["branches"]
    require_hook(
        isinstance(branches, dict) and branches,
        "Missing branch mappings",
    )
    for branch, rule in branches.items():
        require_hook(not branch.startswith("-"), "Invalid branch")
        git("check-ref-format", "refs/heads/" + branch)
        environment = rule["environment"]
        require_hook(
            set(rule) == {"environment", "envFile"}
            and re.fullmatch(r"[A-Za-z0-9_][\w.-]*", environment)
            and environment != "production"
            and rule["envFile"]
            == f".env.github.{environment}.local",
            "Invalid environment or filename",
        )
    return data


def verify_hook_url(repo, url):
    allowed = {
        prefix + repo + suffix
        for prefix in (
            "git@github.com:",
            "ssh://git@github.com/",
            "https://github.com/",
        )
        for suffix in ("", ".git")
    }
    require_hook(
        url in allowed,
        "Push URL does not match the configured repository",
    )


def run_hook_sync(data, branch, write):
    rule = data["branches"][branch]
    path = rule["envFile"]
    require_hook(
        not git("ls-files", "--", path)
        and git("check-ignore", "--", path) == path,
        "The environment file must be ignored and untracked",
    )
    require_hook(
        Path(path).is_file() and not Path(path).is_symlink(),
        "Missing or unsafe " + path,
    )
    command = [
        sys.executable,
        "-I",
        "-B",
        str(Path(__file__).resolve()),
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


def run_hook_refs(data, url):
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
    require_hook(
        len(selected) == 1,
        "Push mapped branches separately to avoid partial cross-environment updates",
    )
    verify_hook_url(data["repo"], url)
    require_hook(
        hook_config() == data,
        "Mapping changed or missing; review it and reinstall the hook",
    )
    run_hook_sync(data, selected.pop(), True)


def hook_main(arguments):
    if arguments == ["--snapshot"]:
        data = hook_config()
        verify_hook_url(
            data["repo"],
            git("remote", "get-url", "--push", "origin"),
        )
        print(json.dumps(data, sort_keys=True, separators=(",", ":")))
    elif len(arguments) == 2 and arguments[0] == "--check-hook":
        data = hook_config()
        verify_hook_url(
            data["repo"],
            git("remote", "get-url", "--push", "origin"),
        )
        require_hook(arguments[1] in data["branches"], "Unmapped branch")
        run_hook_sync(data, arguments[1], False)
    elif len(arguments) == 4 and arguments[0] == "--run":
        run_hook_refs(json.loads(arguments[1]), arguments[3])
    else:
        sys.exit("Usage: sync.sh --check-hook BRANCH")


if __name__ == "__main__":
    if sys.argv[1:2] in (
        ["--snapshot"],
        ["--check-hook"],
        ["--run"],
    ):
        try:
            hook_main(sys.argv[1:])
        except json.JSONDecodeError:
            sys.exit("Invalid JSON configuration")
        except ValueError as error:
            sys.exit(str(error))
        except (KeyError, AttributeError, TypeError, OSError, subprocess.CalledProcessError):
            sys.exit("Check repository, ignored environment file and hook configuration")
    else:
        try:
            sync_main()
        except Invalid as error:
            sys.exit(str(error))
        except (OSError, ValueError, UnicodeError):
            sys.exit("Check file access, UTF-8 and URL format")
