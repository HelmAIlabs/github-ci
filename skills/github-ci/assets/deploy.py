"""Validate and deploy GitHub Environment values through a provider adapter."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib import error as urlerror
from urllib import request as urlrequest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_contract import (  # noqa: E402
    KEY,
    Invalid,
    check,
    matches_patterns,
    relative_path,
    string_patterns,
    unique_object,
    validate_manifest_rules,
    validate_rules,
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Invalid("Invalid arguments. See --help.")


def command_list(value, label, *, required=True):
    if value is None and not required:
        return []
    check(
        isinstance(value, list)
        and value
        and all(isinstance(item, str) and item for item in value),
        f"Invalid {label}",
    )
    return value


def options():
    parser = Parser(allow_abbrev=False)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--target", default="deploy")
    parser.add_argument("--environment", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    check(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}", args.environment),
        "Invalid environment",
    )
    return args


def schema_fields(filename):
    path = Path(filename)
    check(
        path.is_file() and not path.is_symlink(),
        "Expected a regular non-symlink schema",
    )
    check(path.stat().st_size <= 2**20, "Schema exceeds 1 MiB")
    fields = {}
    group = None
    for number, raw in enumerate(
        path.read_text(encoding="utf-8-sig").split("\n"), 1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            if line in ("# [variables]", "# [secrets]"):
                group = line[3:-1]
            continue
        key, separator, _ = line.partition("=")
        check(
            group
            and separator
            and KEY.fullmatch(key)
            and key not in fields
            and not key.startswith(("GITHUB_", "RUNNER_"))
            and key
            not in (
                "PATH",
                "BASH_ENV",
                "NODE_OPTIONS",
                "LD_PRELOAD",
                "ENV",
                "SHELL",
            ),
            f"Invalid schema line {number}",
        )
        fields[key] = group
    check(fields, "Schema has no fields")
    return fields


def load_manifest(filename):
    path = Path(filename)
    check(
        path.is_file() and not path.is_symlink(),
        "Expected a regular non-symlink manifest",
    )
    check(path.stat().st_size <= 2**20, "Manifest exceeds 1 MiB")
    try:
        data = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=unique_object,
        )
    except json.JSONDecodeError:
        raise Invalid("Invalid manifest JSON") from None
    check(
        isinstance(data, dict)
        and type(data.get("version")) is int
        and data["version"] == 1,
        "Unsupported manifest version",
    )
    source = relative_path(
        data.get("source", ".env.github.example"),
        "manifest source",
    )
    targets = data.get("targets")
    check(isinstance(targets, dict), "Manifest targets must be an object")
    github = targets.get("github")
    check(
        isinstance(github, dict)
        and github.get("type") == "github-environment",
        "Missing github-environment target",
    )
    return data, source


def target_config(manifest, target_name):
    targets = manifest["targets"]
    target = targets.get(target_name)
    check(isinstance(target, dict), "Missing deploy target: " + target_name)
    provider = target.get("type")
    check(
        provider in PROVIDERS,
        "Unsupported deploy provider: " + str(provider),
    )
    string_patterns(
        target.get("include", ["*"]),
        "deploy include patterns",
    )
    string_patterns(
        target.get("exclude", []),
        "deploy exclude patterns",
        allow_empty=True,
    )
    for route in ("build", "runtimeSecrets", "deploy"):
        string_patterns(
            target.get(route, []),
            f"deploy {route} patterns",
            allow_empty=True,
        )
    commands = target.get("commands")
    check(isinstance(commands, dict), "Missing deploy commands")
    check(
        set(commands) <= {"build", "deploy", "healthcheck"},
        "Invalid deploy commands",
    )
    command_list(commands.get("build"), "build command", required=False)
    command_list(commands.get("deploy"), "deploy command")
    if "healthcheck" in commands:
        healthcheck = commands["healthcheck"]
        check(
            isinstance(healthcheck, dict)
            and set(healthcheck) <= {
                "urlEnv",
                "path",
                "attempts",
                "delaySeconds",
                "expectedStatus",
            },
            "Invalid healthcheck",
        )
        check(
            isinstance(healthcheck.get("urlEnv"), str)
            and KEY.fullmatch(healthcheck["urlEnv"]),
            "Invalid healthcheck urlEnv",
        )
        check(
            isinstance(healthcheck.get("path", "/"), str),
            "Invalid healthcheck path",
        )
        check(
            type(healthcheck.get("attempts", 12)) is int
            and 1 <= healthcheck.get("attempts", 12) <= 100,
            "Invalid healthcheck attempts",
        )
        check(
            type(healthcheck.get("delaySeconds", 5)) in (int, float)
            and 0 <= healthcheck.get("delaySeconds", 5) <= 300,
            "Invalid healthcheck delay",
        )
        check(
            type(healthcheck.get("expectedStatus", 200)) is int
            and 100 <= healthcheck.get("expectedStatus", 200) <= 599,
            "Invalid healthcheck expectedStatus",
        )
    return target


def build_plan(fields, target):
    include = target.get("include", ["*"])
    exclude = target.get("exclude", [])
    return {
        key: (kind, os.environ[key])
        for key, kind in fields.items()
        if matches_patterns(key, include)
        and not matches_patterns(key, exclude)
        and key in os.environ
        and os.environ[key].strip()
    }


def selected_keys(fields, target, route):
    include = target.get("include", ["*"])
    exclude = target.get("exclude", [])
    patterns = target.get(route, [])
    return [
        key
        for key in fields
        if matches_patterns(key, include)
        and not matches_patterns(key, exclude)
        and matches_patterns(key, patterns)
    ]


def filtered_env(schema_keys, selected, plan):
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in schema_keys
    }
    for key in selected:
        if key in plan:
            env[key] = plan[key][1]
    return env


def run_command(command, env, replacements):
    argv = []
    for value in command:
        for name, replacement in replacements.items():
            value = value.replace("{" + name + "}", replacement)
        argv.append(value)
    result = subprocess.run(argv, env=env)
    check(result.returncode == 0, "Command failed: " + command[0])


def check_health(config, plan, environment):
    url_env = config["urlEnv"]
    check(url_env in plan, "Missing healthcheck URL field: " + url_env)
    base = plan[url_env][1].rstrip("/")
    path = config.get("path", "/")
    path = path.replace("{environment}", environment)
    path = path.replace("{GITHUB_SHA}", os.environ.get("GITHUB_SHA", ""))
    if not path.startswith("/"):
        path = "/" + path
    attempts = config.get("attempts", 12)
    delay = float(config.get("delaySeconds", 5))
    expected = config.get("expectedStatus", 200)
    for attempt in range(attempts):
        try:
            with urlrequest.urlopen(base + path, timeout=20) as response:
                if response.status == expected:
                    return
        except (urlerror.URLError, OSError):
            pass
        if attempt + 1 < attempts and delay:
            time.sleep(delay)
    raise Invalid("Deployment healthcheck failed")


class CommandProvider:
    def deploy(self, args, target, fields, plan, manifest):
        build_keys = selected_keys(fields, target, "build")
        runtime_keys = selected_keys(fields, target, "runtimeSecrets")
        deploy_keys = selected_keys(fields, target, "deploy")
        commands = target["commands"]
        runtime = {
            key: plan[key][1] for key in runtime_keys if key in plan
        }
        print(
            f"{args.target} / {args.environment} build={len(build_keys)} "
            f"runtime_secrets={len(runtime)} deploy={len(deploy_keys)}",
            flush=True,
        )
        if not args.apply:
            print("Preview only")
            return
        schema_keys = set(fields)
        if commands.get("build"):
            run_command(
                commands["build"],
                filtered_env(schema_keys, build_keys, plan),
                {},
            )
        with tempfile.TemporaryDirectory(prefix="github-ci-") as directory:
            os.chmod(directory, 0o700)
            secrets_file = Path(directory) / "runtime-secrets.json"
            secrets_file.write_text(json.dumps(runtime), encoding="utf-8")
            os.chmod(secrets_file, 0o600)
            run_command(
                commands["deploy"],
                filtered_env(schema_keys, deploy_keys, plan),
                {
                    "runtime_secrets_file": str(secrets_file),
                    "environment": args.environment,
                },
            )
        if "healthcheck" in commands:
            check_health(commands["healthcheck"], plan, args.environment)


PROVIDERS = {
    "command": CommandProvider,
    "cloudflare-worker": CommandProvider,
}


def main():
    args = options()
    manifest, source = load_manifest(args.manifest)
    fields = schema_fields(source)
    target = target_config(manifest, args.target)
    if target["type"] == "cloudflare-worker":
        check(
            "runtimeSecrets" in target,
            "cloudflare-worker target requires runtimeSecrets",
        )
    rules = validate_manifest_rules(manifest.get("validators", []))
    rules += validate_manifest_rules(target.get("validators", []))
    include = target.get("include", ["*"])
    exclude = target.get("exclude", [])
    included_keys = [
        key
        for key in fields
        if matches_patterns(key, include)
        and not matches_patterns(key, exclude)
    ]
    plan = build_plan(fields, target)
    validate_rules(rules, included_keys, plan, args.environment)
    routed = set()
    for route in ("build", "runtimeSecrets", "deploy"):
        routed.update(selected_keys(fields, target, route))
    healthcheck = target["commands"].get("healthcheck")
    if healthcheck:
        url_env = healthcheck["urlEnv"]
        check(url_env in included_keys, "Healthcheck URL field is not deployable")
        routed.add(url_env)
    unrouted = [key for key in included_keys if key not in routed]
    if unrouted:
        raise Invalid("Unrouted deploy config field: " + unrouted[0])
    deploy_command = target["commands"]["deploy"]
    if selected_keys(fields, target, "runtimeSecrets"):
        check(
            any("{runtime_secrets_file}" in value for value in deploy_command),
            "deploy command must reference {runtime_secrets_file}",
        )
    provider = PROVIDERS[target["type"]]()
    provider.deploy(args, target, fields, plan, manifest)


if __name__ == "__main__":
    try:
        main()
    except Invalid as error:
        sys.exit(str(error))
    except (OSError, ValueError, TypeError, KeyError):
        sys.exit("Check manifest, environment values and provider configuration")
