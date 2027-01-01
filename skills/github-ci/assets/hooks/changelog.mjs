import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { pathToFileURL } from "node:url";

const groups = {
  新增: ["feat"],
  优化: ["perf", "refactor", "style", "ui"],
  修复: ["fix", "revert", "hotfix"],
  工程改进: ["ci", "build", "test", "docs", "chore"],
  其他: [],
};

function escapeTitle(text) {
  return text
    .replace(/[\u0000-\u001f\u202a-\u202e\u2066-\u2069]/g, " ")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/([\\`*_{}[\]()!|~])/g, "\\$1")
    .replace(/@/g, "&#64;");
}

function scope(path) {
  if (/^server\/migrations\//.test(path)) return "数据库迁移";
  if (/^(.+\.test\.[^/]+|tests\/.+|ops\/browser.mjs)$/.test(path))
    return "自动化测试";
  if (path.startsWith(".githooks/")) return "本地 Git 钩子";
  if (path.startsWith(".github/")) return "GitHub 自动化";
  if (path.startsWith("web/")) return "Web 前端";
  if (path.startsWith("server/")) return "服务端";
  if (path.startsWith("shared/")) return "共享数据与规则";
  if (path.startsWith("skills/")) return "Skill";
  if (path.startsWith("docs/") || path.endsWith(".md")) return "文档";
  return "其他文件";
}

const fields = {
  Change: "变更内容",
  Impact: "使用影响",
  Verify: "验证方式",
  Deploy: "部署注意事项",
};
const repo = "https://github.com/REPO_SLUG";
export function update(before, after, cwd = process.cwd()) {
  if (![before, after].every((s) => /^[a-f0-9]{40}$/.test(s)))
    throw Error("Invalid commit range");
  const git = (...args) =>
    execFileSync("git", args, {
      cwd,
      encoding: "utf8",
      maxBuffer: 16 * 1024 * 1024,
      stdio: ["ignore", "pipe", "pipe"],
    }).trim();
  const file = cwd + "/CHANGELOG.md";
  const doc = existsSync(file)
    ? readFileSync(file, "utf8")
    : "# 变更日志\n\n按 main 合并记录，日期使用北京时间。\n";
  const marker = "<!-- push:" + after + " -->";
  if (doc.includes(marker)) return false;
  const range = before + ".." + after;
  let commits = git(
    "log",
    "--no-merges",
    "--reverse",
    "--format=%H%x00%s%x00%b%x00",
    range,
    "--",
    ".",
    ":(exclude)CHANGELOG.md",
  );
  if (!commits) {
    if (
      !git(
        "diff",
        "--name-only",
        before,
        after,
        "--",
        ".",
        ":(exclude)CHANGELOG.md",
      )
    )
      return false;
    commits = git("show", "-s", "--format=%H%x00%s%x00%b%x00", after);
  }
  const sections = new Map(Object.keys(groups).map((key) => [key, []]));
  const records = commits.split("\0");
  let count = 0;
  for (let i = 0; i < records.length - 1; i += 3) {
    const sha = records[i].trim(),
      title = records[i + 1],
      body = records[i + 2];
    const match = title?.match(/^([a-z]+)(?:\([^)]+\))?(!)?:\s*(.+)$/i);
    const name =
      Object.keys(groups).find((k) =>
        groups[k].includes(match?.[1].toLowerCase()),
      ) ?? "其他";
    const text =
      (match?.[2] ? "不兼容变更 · " : "") + (match?.[3] || title || "无标题");
    count++;
    const notes = [];
    for (const line of body.split("\n")) {
      const match = line.match(/^(Change|Impact|Verify|Deploy):\s+(.+)$/);
      if (match)
        notes.push(
          "  - **" + fields[match[1]] + "**　" + escapeTitle(match[2]),
        );
    }
    sections
      .get(name)
      .push(
        [
          "- " +
            escapeTitle(text) +
            " [`" +
            sha.slice(0, 7) +
            "`](" +
            repo +
            "/commit/" +
            sha +
            ")",
          ...notes,
        ].join("\n"),
      );
  }
  const stats = git(
    "diff",
    "--no-renames",
    "--numstat",
    "-z",
    before,
    after,
    "--",
    ".",
    ":(exclude)CHANGELOG.md",
  );
  let added = 0,
    removed = 0,
    files = 0;
  const modules = new Map();
  for (const row of stats.split("\0").filter(Boolean)) {
    const [plus, minus, ...parts] = row.split("\t");
    const area = scope(parts.join("\t"));
    modules.set(area, (modules.get(area) ?? 0) + 1);
    files++;
    added += Number(plus) || 0;
    removed += Number(minus) || 0;
  }
  const date = new Date(git("show", "-s", "--format=%cI", after))
    .toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" })
    .slice(0, 16);
  const label = before.slice(0, 7) + ".." + after.slice(0, 7);
  const areas = Array.from(
    modules,
    ([name, count]) => name + "（" + count + "）",
  ).join("、");
  const entry = [
    marker +
      "\n## " +
      date +
      " · " +
      (Array.from(modules.keys()).slice(0, 2).join("与") || "代码变更") +
      " · " +
      count +
      " 项变更",
    "**涉及范围**　" +
      (areas || "无净文件变更") +
      "\n\n" +
      files +
      " 个文件 · 新增 " +
      added +
      " 行 · 删除 " +
      removed +
      " 行 · [查看完整差异 `" +
      label +
      "`](" +
      repo +
      "/compare/" +
      before +
      "..." +
      after +
      ")",
    ...Array.from(sections, ([name, items]) =>
      items.length ? "### " + name + "\n\n" + items.join("\n") : "",
    ).filter(Boolean),
    ...(modules.has("数据库迁移")
      ? ["> **数据库迁移文件有变更**，发布前请核对迁移顺序和数据兼容性。"]
      : []),
  ].join("\n\n");
  // A newer push may have completed first. Keep entries in main ancestry order.
  let index = doc.length;
  for (const m of doc.matchAll(/^<!-- push:([0-9a-f]{40}) -->$/gm)) {
    let ancestor = false;
    try {
      ancestor = git("merge-base", m[1], after) === m[1];
    } catch (error) {
      if (git("rev-parse", "--is-shallow-repository") !== "true" ||
          (error.status !== 1 && git("rev-list", "--ignore-missing", "-1", m[1] + "^{commit}")))
        throw error;
      // A marker already recorded in the previous main tree predates this merge.
      if (git("merge-base", before, after) !== before ||
          !git("show", before + ":CHANGELOG.md").split("\n").includes(m[0]))
        throw Error("Cannot order changelog entries. Fetch full history and retry.");
      ancestor = true;
    }
    if (ancestor) {
      index = m.index;
      break;
    }
  }
  writeFileSync(
    file,
    doc.slice(0, index).trimEnd() +
      "\n\n" +
      entry +
      "\n" +
      (index < doc.length ? "\n" + doc.slice(index) : ""),
  );
  return true;
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  update(process.argv[2], process.argv[3]);
