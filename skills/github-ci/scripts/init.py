"""Generate standalone files in the current repository. Preview unless --apply."""
import argparse
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

assets = Path(__file__).resolve().parents[1] / "assets"
VERIFY_REF = "48f99e8933781d68f3b6765565b86c80406ed2c8"
SENSITIVE = re.compile(
    r"(?:^|_)(?:SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|API_?KEY|ACCESS_KEY|"
    r"SIGNING_KEY|DATABASE_URL|CONNECTION_STRING|CREDENTIALS?)(?:_|$)"
)
TOKEN = re.compile(
    r"gh[pousr]_|github_pat_|[sr]k_(?:live|test)_|whsec_|"
    r"-----BEGIN .*PRIVATE KEY|://[^/\s]+:[^/\s]+@|Bearer\s+",
    re.I,
)
SETUP = """      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
      - uses: actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce
        with:
          node-version: @NODE@
          package-manager-cache: false
@INSTALL@"""
parser = argparse.ArgumentParser(
    description=(
        "Generate preview files for github-ci unless --apply is passed. "
        "There is no implicit workflow mode: choose --shared or --workflows."
    ),
    epilog="""Workflow modes (mutually exclusive):
  --shared          Generate only .github/workflows/ci.yml, pinned to
                    HelmAIlabs/github-ci. With --deploy, add the project
                    ci:deploy job to the same file.
  --workflows       Generate independent .github/workflows/verify.yml,
                    config.yml and deploy.yml.
  --mode MODE       Explicit alias for --shared or --workflows.

Defaults:
  Preview only unless --apply; Node 24; main is the production branch.
  Production deployment is manual unless --auto-prod is explicitly passed.
  Standalone verification prefers scripts["ci:verify"], then scripts["check"],
  and only falls back to individual lint/test/build steps when neither exists.

Bare $github-ci must ask the user which mode to use before running this script.
--env-sync requires the github-env-sync Skill (or GITHUB_ENV_SYNC_SKILL_DIR).

Config-driven deployment:
  .github/config-sync.json is detected automatically. When it defines
  targets.deploy, the generator installs assets/deploy.py and no project
  ci:deploy script is required. Routes and validators come from the manifest.
""",
    formatter_class=argparse.RawDescriptionHelpFormatter,
)
parser.add_argument(
    "--apply",
    action="store_true",
    help="Write new files; without it, only preview what would be generated",
)
parser.add_argument(
    "--upgrade",
    action="store_true",
    help="Allow updating existing github-ci-managed files after preview and confirmation",
)
mode = parser.add_mutually_exclusive_group()
mode.add_argument(
    "--workflows",
    action="store_true",
    help="Generate independent verify.yml, config.yml and deploy.yml",
)
mode.add_argument(
    "--shared",
    action="store_true",
    help="Generate one ci.yml pinned to HelmAIlabs/github-ci",
)
mode.add_argument(
    "--mode",
    choices=("shared", "workflows"),
    dest="mode_name",
    help="Explicit alias for --shared or --workflows",
)
parser.add_argument(
    "--deploy",
    action="store_true",
    help="Add deployment to --shared mode (--workflows always includes Deploy)",
)
parser.add_argument("--changelog", action="store_true", help="Generate local Changelog hooks")
parser.add_argument(
    "--env-sync",
    action="store_true",
    help="Include the branch environment sync hook from github-env-sync",
)
parser.add_argument("--staging", help="Allow deployment from this staging branch")
parser.add_argument(
    "--auto-prod",
    action="store_true",
    help="Allow production deployment from a push (requires explicit authorization)",
)
parser.add_argument(
    "--verify-script",
    help="Explicit package script for Verify (overrides script inference)",
)
parser.add_argument(
    "--parallel-verify",
    action="store_true",
    help="Split atomic Verify scripts into parallel checks, unit and build jobs",
)
parser.add_argument(
    "--code-review",
    action="store_true",
    help="Generate a blocking pre-commit hook using package.json ci:review",
)
parser.add_argument("--node", type=int, default=24, help="Node.js version (default: 24)")
parser.add_argument(
    "--require",
    action="append",
    default=[],
    help="Declare a required environment field; repeat for multiple fields",
)
parser.add_argument(
    "--manifest",
    help="Use .github/config-sync.json for manifest-driven deployment",
)
parser.add_argument("--project-env-sync", action="store_true", help="Map staging for an existing project-owned push hook")
parser.add_argument("--migrate-merge-branch", action="store_true", help="Migrate legacy develop/main merge helpers to dev_ci/main")
parser.add_argument("--verify-push", help="Extra branch for standalone Verify pushes")
parser.add_argument("--push-path", action="append", default=[], help="Restrict push triggers to matching paths")
parser.add_argument("--auto-deploy-var", help="Require this repository variable to equal true for push deployments")
parser.add_argument("--concurrency-prefix", help="Keep the branch deployment concurrency group prefix")
parser.add_argument("--deploy-name", help="Display name of the deployment job")
parser.add_argument("--strict-deploy", action="store_true", help="Also require Verify and Config on manual runs")
parser.add_argument("--config-check", action="store_true", help="Run read-only ci:config in Config")
args = parser.parse_args()
if args.mode_name == "shared":
    args.shared = True
elif args.mode_name == "workflows":
    args.workflows = True

manifest_file = None
manifest_data = None
manifest_target = None
schema_path = ".env.github.example"


def require(test, message):
    if not test:
        raise SystemExit(message)


def git(*parts):
    return subprocess.check_output(["git", *parts], text=True).strip()


def template(name):
    return (assets / name).read_text().rstrip()


def shared_caller(branches, node):
    return f"""name: CI
on:
  pull_request:
  workflow_dispatch:
  push:
    branches: {json.dumps(branches)}
permissions:
  contents: read
jobs:
  verify:
    uses: HelmAIlabs/github-ci/.github/workflows/verify.yml@{VERIFY_REF}
    with:
      node: {node}"""


def env_sync_root():
    script = Path(__file__).absolute()
    override = os.environ.get("GITHUB_ENV_SYNC_SKILL_DIR")
    if override:
        candidates = [Path(override)]
    else:
        candidates = [
            script.parents[2] / "github-env-sync",
            script.resolve().parents[2] / "github-env-sync",
            Path.home() / ".agents/skills/github-env-sync",
            Path.home() / ".codex/skills/github-env-sync",
        ]
    for candidate in candidates:
        if all(
            (candidate / "scripts" / name).is_file()
            for name in ("sync.py", "sync.sh")
        ):
            return candidate
    require(
        False,
        "--env-sync requires the github-env-sync Skill; install it or set "
        "GITHUB_ENV_SYNC_SKILL_DIR",
    )


def variable_looks_secret(key, value=""):
    return bool(SENSITIVE.search(key) or TOKEN.search(value))


def load_deploy_manifest():
    global manifest_file, manifest_data, manifest_target, schema_path
    requested = args.manifest or ".github/config-sync.json"
    path = Path(requested)
    if args.manifest is None and not path.exists():
        return
    require(
        not path.is_absolute()
        and ".." not in path.parts
        and re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", requested),
        "Manifest must be a safe repository-relative path",
    )
    require(
        path.is_file() and not path.is_symlink(),
        "Expected a regular non-symlink manifest",
    )
    require(path.stat().st_size <= 2**20, "Manifest exceeds 1 MiB")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        raise SystemExit("Invalid manifest JSON")
    require(
        isinstance(data, dict)
        and type(data.get("version")) is int
        and data["version"] == 1,
        "Unsupported manifest version",
    )
    source = data.get("source", ".env.github.example")
    require(
        isinstance(source, str)
        and source
        and not Path(source).is_absolute()
        and ".." not in Path(source).parts,
        "Invalid manifest source",
    )
    targets = data.get("targets")
    require(isinstance(targets, dict), "Manifest targets must be an object")
    target = targets.get("deploy")
    if target is not None:
        require(isinstance(target, dict), "Invalid deploy target in manifest")
        require(
            target.get("type") in ("cloudflare-worker", "command"),
            "Unsupported deploy provider",
        )
        commands = target.get("commands")
        require(
            isinstance(commands, dict)
            and isinstance(commands.get("deploy"), list)
            and commands["deploy"]
            and all(
                isinstance(value, str) and value
                for value in commands["deploy"]
            ),
            "Deploy target requires a command list",
        )
    manifest_file = path.as_posix()
    manifest_data = data
    manifest_target = target
    schema_path = source


def route_fields(fields, target):
    include = target.get("include", ["*"])
    exclude = target.get("exclude", [])
    return [
        key
        for key in fields
        if any(fnmatch.fnmatchcase(key, pattern) for pattern in include)
        and not any(fnmatch.fnmatchcase(key, pattern) for pattern in exclude)
    ]


def required_fields(fields, target):
    required = list(args.require)
    if manifest_data is None or target is None:
        return required
    rules = list(manifest_data.get("validators", []))
    rules += target.get("validators", [])
    selected = route_fields(fields, target)
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        if rule.get("type") != "required" and rule.get("required") is not True:
            continue
        match = rule.get("match")
        patterns = [match] if isinstance(match, str) else match
        if not isinstance(patterns, list):
            continue
        for key in selected:
            if any(
                isinstance(pattern, str)
                and fnmatch.fnmatchcase(key, pattern)
                for pattern in patterns
            ) and key not in required:
                required.append(key)
    return required


def schema():
    fields = {}
    group = None
    for line in Path(schema_path).read_text().splitlines():
        line = line.strip()
        if line in ("# [variables]", "# [secrets]"):
            group = line[3:-1]
        elif line and not line.startswith("#"):
            key, sep, value = line.partition("=")
            require(group and sep and re.fullmatch("[A-Z][A-Z_0-9]*", key)
                    and key not in fields and not key.startswith(("GITHUB_", "RUNNER_"))
                    and key not in ("PATH","BASH_ENV","NODE_OPTIONS","LD_PRELOAD","ENV","SHELL"),
                    "Invalid, duplicate or reserved schema field")
            require(
                group != "variables" or not variable_looks_secret(key, value),
                "Secret-like field must use [secrets]: " + key,
            )
            fields[key] = group
    require(fields and set(args.require) <= fields.keys(), "Check schema and required fields")
    return fields


def workflows():
    pkg = json.loads(Path("package.json").read_text())
    scripts = pkg["scripts"]
    locks = [pm for pm, path in [("npm","package-lock.json"),("pnpm","pnpm-lock.yaml"),
                                ("yarn","yarn.lock")] if Path(path).is_file()]
    require(len(locks)==1, "Expected one lockfile")
    pm = locks[0]
    install = ["npm ci"]
    if pm != "npm":
        version = pkg.get("packageManager","")
        require(re.fullmatch(pm+r"@\d+\.\d+\.\d+(?:\+sha\d+\.[a-f0-9]+)?",version),
                "Pin packageManager in package.json")
        install = ["npm install --global corepack@0.34.5", "corepack enable",
                   pm+" install "+("--immutable" if pm=="yarn" and not version.startswith("yarn@1.") else "--frozen-lockfile")]
    if args.shared:
        require(
            "build:ci" in scripts or "build" in scripts,
            "Provide build or build:ci for shared verification",
        )
        checks = []
        directory = Path(".github/workflows")
        require(not any(directory.glob("*.y*ml")) or
                all(p.name == "ci.yml" for p in directory.glob("*.y*ml")),
                "Existing workflows detected; generate in a temporary copy and merge manually")
        branches = ["main"] + ([args.staging] if args.staging else [])
        caller = shared_caller(branches, args.node)
        target = ".github/workflows/ci.yml"
        if not args.deploy:
            files[target] = caller + "\n"
            return
    elif args.parallel_verify:
        checks = [
            key
            for key in ("lint", "locale:check", "typecheck")
            if key in scripts
        ]
        unit_checks = ["test"] if "test" in scripts else []
        build = "build:ci" if "build:ci" in scripts else "build"
        require(build in scripts, "Provide build:ci or build")
        require(
            bool(checks or unit_checks),
            "Provide atomic lint, locale:check, typecheck or test scripts",
        )
    elif args.verify_script:
        require(
            args.verify_script in scripts,
            f"Unknown verify script: {args.verify_script}",
        )
        checks = [args.verify_script]
    elif "ci:verify" in scripts:
        checks = ["ci:verify"]
    elif "check" in scripts:
        checks = ["check"]
    else:
        checks = [
            key
            for key in ("lint", "locale:check", "typecheck", "test")
            if key in scripts
        ]
        build = "build:ci" if "build:ci" in scripts else "build"
        require(build in scripts, "Provide ci:verify, check, build:ci or build")
        checks.append(build)
    manifest_deploy = manifest_target is not None
    require(
        manifest_deploy or "ci:deploy" in scripts,
        "Provide a deploy manifest or project-owned ci:deploy before generating workflows",
    )
    fields = schema()
    required = required_fields(fields, manifest_target)
    require(
        manifest_deploy or args.require,
        "Specify --require for each mandatory environment field",
    )
    if manifest_deploy:
        files[".github/github-ci/deploy.py"] = template("deploy.py") + "\n"
        files[".github/github-ci/config_contract.py"] = (
            template("config_contract.py") + "\n"
        )
    guard = "github.ref == 'refs/heads/main'"
    pushes = ["main"] if args.auto_prod else []
    if args.staging:
        pushes.append(args.staging)
        guard += " || github.ref == 'refs/heads/"+args.staging+"'"
    required_secrets = [
        key
        for key in fields
        if fields[key] == "secrets" and (key in required or args.config_check)
    ]
    config_secret_declaration = ""
    config_secret_mapping = ""
    if required_secrets:
        config_secret_declaration = (
            "    secrets:\n"
            + "\n".join(
                "      " + key + ": { required: false }"
                for key in required_secrets
            )
            + "\n"
        )
        config_secret_mapping = (
            "    secrets:\n"
            + "\n".join(
                "      " + key + ": ${{ secrets." + key + " }}"
                for key in required_secrets
            )
            + "\n"
        )
    targets = []
    for branch in ["main"] + ([args.staging] if args.staging else []):
        patterns = ["workflow_dispatch:refs/heads/" + branch]
        if branch in pushes:
            patterns.append("push:refs/heads/" + branch)
        environment = "prod" if branch == "main" else "staging"
        targets.append('            ' + '|'.join(patterns) +
                       ') echo "environment=' + environment + '" >> "$GITHUB_OUTPUT" ;;')
    group = "${{ github.ref }}"
    if args.auto_deploy_var:
        group = ("${{ github.event_name == 'push' && vars." + args.auto_deploy_var +
                 " != 'true' && github.run_id || github.ref }}")
    paths = "\n    paths: " + json.dumps(args.push_path) if args.push_path else ""
    verify_push = ""
    if args.verify_push:
        verify_push = "  push:\n    branches: " + json.dumps([args.verify_push]) + paths + "\n"
    push_guard = ""
    if args.auto_deploy_var:
        push_guard = "vars." + args.auto_deploy_var + " == 'true' && "
    passed = "needs.verify.result == 'success' && needs.config.result == 'success'"
    manual = "github.event_name == 'workflow_dispatch'"
    if args.strict_deploy:
        manual = "(" + manual + " && " + passed + ")"
    else:
        manual = "(" + manual + " && needs.config.result == 'success')"
    parallel_jobs = ""
    if args.parallel_verify:
        parallel_groups = []
        if checks:
            parallel_groups.append(("checks", checks))
        if unit_checks:
            parallel_groups.append(("unit", unit_checks))
        parallel_groups.append(("build", [build]))
        job_blocks = []
        for name, steps in parallel_groups:
            lines = [
                "  " + name + ":",
                "    runs-on: ubuntu-latest",
                "    timeout-minutes: 20",
                "    steps:",
                "@SETUP@",
            ]
            lines.extend(
                "      - run: " + pm + " run " + script for script in steps
            )
            job_blocks.append("\n".join(lines))
        parallel_jobs = "\n\n".join(job_blocks)
    def env_block(keys):
        return "\n".join(
            "          " + key + ": ${{ " +
            ("vars" if fields[key] == "variables" else "secrets") + "." + key + " }}"
            for key in keys
        )

    replacements = {
        "TARGETS": "\n".join(targets),
        "GROUP": (args.concurrency_prefix or "deploy") + "-" + group,
        "RELEASE_ENV": ("${{ github.ref == 'refs/heads/main' && 'prod' || 'staging' }}"
                        if args.shared else "${{ needs.config.outputs.environment }}"),
        "VERIFY_PUSH": verify_push,
        "VERIFY_IF": ("    if: github.event_name != 'push' || !github.event.deleted\n"
                      if args.strict_deploy else "    if: github.event_name == 'push' && !github.event.deleted\n"),
        "DEPLOY_NAME": "    name: " + args.deploy_name + "\n" if args.deploy_name else "",
        "DEPLOY_GATE": "(" + manual + " ||\n       (github.event_name == 'push' && !github.event.deleted && " + push_guard + passed + "))",
        "JOBS": parallel_jobs,
        "SETUP":SETUP,
        "NODE":str(args.node),
        "INSTALL":"\n".join("      - run: "+cmd for cmd in install),
        "CHECKS":"\n".join("      - run: "+pm+" run "+key for key in checks),
        "PM":pm,"GUARD":guard,
        "PUSH": "  push:\n    branches: "+json.dumps(pushes) + paths if pushes else "",
        "ENV": env_block(fields),
        "REQUIRED_ENV": env_block(required),
        "REQUIRED":" ".join(required),
        "DEPLOY": (
            f'python3 .github/github-ci/deploy.py --manifest {manifest_file} '
            '--target deploy --environment "$DEPLOY_ENV" --apply'
            if manifest_deploy
            else pm + " run ci:deploy"
        ),
        "CALL_SECRETS": config_secret_declaration,
        "CONFIG_SECRETS": config_secret_mapping,
    }
    if args.shared:
        # The caller owns the environment and explicit credential mapping.
        trigger = "github.event_name == 'workflow_dispatch'"
        if pushes:
            refs = " || ".join("github.ref == 'refs/heads/" + b + "'" for b in pushes)
            trigger += " || (github.event_name == 'push' && (" + refs + "))"
        body = template("deploy.yml").split("    runs-on: ", 1)[1]
        body = body.replace("    steps:\n", "    concurrency:\n      group: deploy-${{ github.ref }}\n      cancel-in-progress: false\n    steps:\n")
        result = (caller + "\n  deploy:\n    needs: verify\n    if: >-\n      (" +
                  guard + ") && (" + trigger + ")\n    runs-on: " + body)
        for key, value in replacements.items():
            result = result.replace("@" + key + "@", value)
        files[target] = result + "\n"
        return
    for name in ("verify.yml","config.yml","deploy.yml"):
        source_name = (
            "verify-parallel.yml"
            if name == "verify.yml" and args.parallel_verify
            else name
        )
        result=template(source_name)
        if name == "config.yml" and args.config_check:
            require("ci:config" in scripts, "--config-check requires project ci:config")
            result = result.replace("      - name: Check required settings", "@SETUP@\n      - name: Check required settings")
            result += "\n" + template("config-check.yml")

        for key,value in replacements.items():
            result=result.replace("@"+key+"@",value)
        files[".github/workflows/"+name]=result+"\n"


require(args.workflows or not any((args.verify_push, args.push_path, args.auto_deploy_var,
        args.deploy_name, args.strict_deploy, args.config_check, args.concurrency_prefix)), "Deployment options require --workflows")
if args.verify_push is not None:
    require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", args.verify_push), "Invalid Verify branch")
    git("check-ref-format", "refs/heads/" + args.verify_push)
if args.concurrency_prefix is not None:
    require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", args.concurrency_prefix), "Invalid concurrency prefix")
if args.deploy_name is not None:
    require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", args.deploy_name), "Invalid deploy name")
if args.auto_deploy_var is not None:
    require(re.fullmatch(r"[A-Z_][A-Z0-9_]*", args.auto_deploy_var), "Invalid deployment variable")
require(all(re.fullmatch(r"[A-Za-z0-9_.*/-]+", item) for item in args.push_path), "Invalid push path")
require(not args.deploy or args.shared, "--deploy requires --shared")
require(not args.auto_prod or args.workflows or args.deploy, "--auto-prod requires deployment")
require(
    not args.parallel_verify or args.workflows,
    "--parallel-verify requires --workflows",
)
require(
    not args.verify_script or args.workflows,
    "--verify-script requires --workflows",
)
require(
    not (args.verify_script and args.parallel_verify),
    "--verify-script and --parallel-verify are mutually exclusive",
)
require(
    args.workflows or args.shared or args.changelog or args.env_sync or args.code_review or args.project_env_sync,
    "Select an explicit mode: --shared (one ci.yml) or --workflows "
    "(verify.yml + config.yml + deploy.yml). For bare $github-ci, confirm the mode first.",
)
require(Path(git("rev-parse","--show-toplevel"))==Path.cwd(),"Run in repository root")
url = git("remote","get-url","--push","--all","origin")
match = re.fullmatch(r"(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?",url)
require(match, "Expected a GitHub origin")
repo = match[1]
if args.staging:
    require(args.staging.lower()!="main" and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*",args.staging),"Invalid staging branch")
    git("check-ref-format","refs/heads/"+args.staging)
load_deploy_manifest()
files = {}
if args.workflows or args.shared:
    workflows()
if args.changelog or args.env_sync or args.code_review:
    files[".githooks/install"] = template("hooks/install")+"\n"
if args.code_review:
    package = Path("package.json")
    project_review = template("hooks/check-review-config")
    if package.exists():
        require(package.is_file() and not package.is_symlink(), "Expected regular package.json")
        try:
            scripts = json.loads(package.read_text(encoding="utf-8-sig")).get("scripts", {})
        except (ValueError, AttributeError):
            raise SystemExit("Expected valid package.json")
        require(isinstance(scripts, dict), "Expected valid package.json scripts")
        if "ci:review" in scripts:
            require(isinstance(scripts["ci:review"], str) and scripts["ci:review"].strip(),
                    "Expected nonempty ci:review command")
            pm = "pnpm" if Path("pnpm-lock.yaml").exists() else "yarn" if Path("yarn.lock").exists() else "npm"
            project_review = pm + " run ci:review"
    files[".githooks/pre-commit"] = template("hooks/pre-commit").replace(
        "@PROJECT_REVIEW@", project_review
    ).rstrip() + "\n"
    files[".githooks/lib/review.py"] = template("hooks/review.py")+"\n"
if args.changelog:
    for name in ("post-merge","changelog.mjs"):
        files[".githooks/"+name] = template("hooks/"+name).replace("REPO_SLUG",repo)+"\n"
if args.migrate_merge_branch:
    require(args.upgrade and args.verify_push == "dev_ci",
            "Merge helper migration requires --upgrade --verify-push dev_ci")
    for name in (".githooks/merge.py", ".githooks/merge_test.py"):
        path = Path(name)
        require(not path.is_symlink() and not path.parent.is_symlink() and path.is_file(),
                "Expected project merge helper " + name)
        source = path.read_text(encoding="utf-8")
        require('"develop"' in source or '"dev_ci"' in source, "Unknown merge helper " + name)
        files[name] = re.sub(r"\bdevelop\b", "dev_ci", source)
if args.project_env_sync:
    require(not args.env_sync and args.staging, "Project sync requires --staging without --env-sync")
    require(Path(".githooks/project-checks").is_file() and Path(".githooks/pre-push").is_file(),
            "Existing project push checks required")
    path = Path(".github/env-sync.json")
    require(not path.is_symlink() and not path.parent.is_symlink() and path.is_file(),
            "Expected existing project sync mapping")
    mapping = json.loads(path.read_text())
    require(mapping.get("repo") == repo and set(mapping) == {"enabled", "repo", "branches"},
            "Unexpected project sync configuration")
    branches = mapping["branches"]
    require(isinstance(branches, dict) and len(branches) == 2 and
            branches.get("main", {}).get("environment") == "prod",
            "Expected production on main and one staging branch")
    stage = next(key for key in branches if key != "main")
    require(branches[stage].get("environment") == "staging", "Expected staging mapping")
    mapping["branches"] = {args.staging: branches[stage], "main": branches["main"]}
    files[str(path)] = json.dumps(mapping, indent=2) + "\n"

if args.env_sync:
    fields = schema()
    github_target = (
        manifest_data.get("targets", {}).get("github")
        if manifest_data
        else None
    )
    if manifest_file:
        require(
            isinstance(github_target, dict)
            and github_target.get("type") == "github-environment",
            "Manifest requires a github-environment target",
        )
    required = required_fields(fields, github_target)
    require(
        manifest_file or args.require,
        "Specify required fields before enabling sync",
    )
    source = env_sync_root()
    for name in ("sync.py","sync.sh","config_contract.py"):
        files[".githooks/lib/env-sync/"+name]=(
            (source/"scripts"/name).read_text().rstrip()+"\n"
        )
    files[".githooks/pre-push"]=template("hooks/pre-push")+"\n"
    environments = (
        github_target.get("environments", {})
        if isinstance(github_target, dict)
        else {}
    )
    branches={
        "main": {
            "environment": "prod",
            "envFile": environments.get("prod", ".env.github.prod.local"),
        }
    }
    if args.staging:
        branches[args.staging]={
            "environment": "staging",
            "envFile": environments.get(
                "staging", ".env.github.staging.local"
            ),
        }
    config=dict(enabled=True,repo=repo,require=required,branches=branches)
    if manifest_file:
        config["manifest"] = manifest_file
    else:
        config["schema"] = schema_path
    files[".github/env-sync.json"]=json.dumps(config,indent=2)+"\n"

def executable(path):
    return path.name in ("pre-commit", "pre-push", "post-merge", "install", "sync.sh", "review.py")


def replace_managed(path, content):
    # Publish only complete files, without modifying other hard links.
    mode = 0o755 if executable(path) else path.stat().st_mode & 0o777
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    temporary = Path(out.name)
    try:
        with out:
            out.write(content)
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


pending=[]
conflicts=[]
updates=[]
for name, content in files.items():
    path=Path(name)
    require(not any(p.is_symlink() for p in (path,*path.parents)), "Unsafe symlink "+name)
    if path.exists():
        require(path.is_file(), "Expected regular file "+name)
        missing_exec = os.name == "posix" and executable(path) and not path.stat().st_mode & 0o100
        if path.read_text()!=content or missing_exec:
            if args.upgrade:
                updates.append(path)
            else:
                conflicts.append(name)
    else:
        pending.append(path)
for path in pending:
    print("new", path)
for path in updates:
    print("update", path)
require(
    not conflicts,
    "Managed files differ; projects must not edit github-ci-managed files. "
    "Run again with --upgrade to preview managed updates after review/confirmation: "
    + ", ".join(conflicts),
)
if args.apply:
    for path in pending:
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("x", encoding="utf-8") as out:
            out.write(files[str(path)])
        if executable(path):
            path.chmod(0o755)
    for path in updates:
        replace_managed(path, files[str(path)])
print("Generated" if args.apply else "Preview",len(pending)+len(updates),"files for",repo)
