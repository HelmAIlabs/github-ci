"""Generate standalone files in the current repository. Preview unless --apply."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import subprocess

assets = Path(__file__).resolve().parents[1] / "assets"
VERIFY_REF = "48f99e8933781d68f3b6765565b86c80406ed2c8"
SETUP = """      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
      - uses: actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce
        with:
          node-version: @NODE@
          package-manager-cache: false
@INSTALL@"""
parser = argparse.ArgumentParser()
parser.add_argument("--apply", action="store_true")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--workflows", action="store_true")
mode.add_argument("--shared", action="store_true", help="Generate one pinned reusable CI caller")
parser.add_argument("--deploy", action="store_true", help="Include project deployment in --shared")
parser.add_argument("--changelog", action="store_true")
parser.add_argument("--env-sync", action="store_true", help="Include the built-in branch environment sync hook")
parser.add_argument("--staging", help="branch for staging")
parser.add_argument("--auto-prod", action="store_true")
parser.add_argument("--node", type=int, default=24)
parser.add_argument("--require", action="append", default=[])
args = parser.parse_args()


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


def env_sync_module():
    spec = importlib.util.spec_from_file_location(
        "github_ci_env_sync", assets / "env-sync" / "sync.py"
    )
    require(spec and spec.loader, "Missing built-in env-sync module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def schema():
    fields = {}
    group = None
    sync = env_sync_module()
    for line in Path(".env.github.example").read_text().splitlines():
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
                group != "variables" or not sync.variable_looks_secret(key, value),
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
    checks = [key for key in ("lint","locale:check","typecheck","check","test") if key in scripts]
    checks.append("build:ci" if "build:ci" in scripts else "build")
    require(checks[-1] in scripts, "Provide build or build:ci")
    if args.shared:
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
    require("ci:deploy" in scripts,
            "Provide build or build:ci and project-owned ci:deploy before generating workflows")
    fields = schema()
    require(args.require, "Specify --require for each mandatory environment field")
    guard = "github.ref == 'refs/heads/main'"
    pushes = ["main"] if args.auto_prod else []
    if args.staging:
        pushes.append(args.staging)
        guard += " || github.ref == 'refs/heads/"+args.staging+"'"
    replacements = {
        "SETUP":SETUP,
        "NODE":str(args.node),
        "INSTALL":"\n".join("      - run: "+cmd for cmd in install),
        "CHECKS":"\n".join("      - run: "+pm+" run "+key for key in checks),
        "PM":pm,"GUARD":guard,
        "PUSH": "  push:\n    branches: "+json.dumps(pushes) if pushes else "",
        "ENV":"\n".join("          "+k+": ${{ "+("vars" if v=="variables" else "secrets")+"."+k+" }}" for k,v in fields.items()),
        "REQUIRED":" ".join(args.require),
    }
    if args.shared:
        # The caller owns the environment and explicit credential mapping.
        trigger = "github.event_name == 'workflow_dispatch'"
        if pushes:
            refs = " || ".join("github.ref == 'refs/heads/" + b + "'" for b in pushes)
            trigger += " || (github.event_name == 'push' && (" + refs + "))"
        body = template("deploy.yml").split("    runs-on: ", 1)[1]
        result = (caller + "\n  deploy:\n    needs: verify\n    if: >-\n      (" +
                  guard + ") && (" + trigger + ")\n    runs-on: " + body)
        for key, value in replacements.items():
            result = result.replace("@" + key + "@", value)
        files[target] = result + "\n"
        return
    for name in ("verify.yml","config.yml","deploy.yml"):
        result=template(name)
        for key,value in replacements.items():
            result=result.replace("@"+key+"@",value)
        files[".github/workflows/"+name]=result+"\n"


require(not args.deploy or args.shared, "--deploy requires --shared")
require(not args.auto_prod or args.workflows or args.deploy, "--auto-prod requires deployment")
require(args.workflows or args.shared or args.changelog or args.env_sync, "Select a module")
require(Path(git("rev-parse","--show-toplevel"))==Path.cwd(),"Run in repository root")
url = git("remote","get-url","--push","--all","origin")
match = re.fullmatch(r"(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?",url)
require(match, "Expected a GitHub origin")
repo = match[1]
if args.staging:
    require(args.staging.lower()!="main" and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*",args.staging),"Invalid staging branch")
    git("check-ref-format","refs/heads/"+args.staging)
files = {}
if args.workflows or args.shared:
    workflows()
if args.changelog or args.env_sync:
    files[".githooks/install"] = template("hooks/install")+"\n"
if args.changelog:
    for name in ("post-merge","changelog.mjs"):
        files[".githooks/"+name] = template("hooks/"+name).replace("REPO_SLUG",repo)+"\n"
if args.env_sync:
    schema()
    require(args.require, "Specify required fields before enabling sync")
    for name in ("sync.py","sync.sh"):
        files[".githooks/lib/env-sync/"+name]=template("env-sync/"+name)+"\n"
    files[".githooks/pre-push"]=template("hooks/pre-push")+"\n"
    branches={"main":{"environment":"prod","envFile":".env.github.prod.local"}}
    if args.staging:
        branches[args.staging]={"environment":"staging","envFile":".env.github.staging.local"}
    config=dict(enabled=True,repo=repo,schema=".env.github.example",require=args.require,branches=branches)
    files[".github/env-sync.json"]=json.dumps(config,indent=2)+"\n"

pending=[]
conflicts=[]
for name, content in files.items():
    path=Path(name)
    require(not any(p.is_symlink() for p in (path,*path.parents)), "Unsafe symlink "+name)
    if path.exists():
        require(path.is_file(), "Expected regular file "+name)
        if path.read_text()!=content:
            conflicts.append(name)
    else:
        pending.append(path)
for path in pending:
    print("new", path)
require(not conflicts,"Preserve existing files; compare manually: "+", ".join(conflicts))
if args.apply:
    for path in pending:
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("x") as out:
            out.write(files[str(path)])
        if path.name in ("pre-push","post-merge","install","sync.sh"):
            path.chmod(0o755)
print("Generated" if args.apply else "Preview",len(pending),"files for",repo)
