import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import {
  mkdtempSync,
  mkdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { update } from "../skills/github-ci/assets/hooks/changelog.mjs";

function git(cwd, ...args) {
  return execFileSync("git", args, {
    cwd,
    encoding: "utf8",
    env: { ...process.env, GIT_COMMITTER_DATE: "2026-12-28T17:00:00Z" },
  }).trim();
}

test("fast-forward, merge, reverse delivery, duplicate and log-only pushes", (t) => {
  const cwd = mkdtempSync(join(tmpdir(), "changelog-"));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  const run = (...args) => git(cwd, ...args);
  run("init", "-b", "main");
  run("config", "user.name", "Test");
  run("config", "user.email", "test@example.org");
  const commit = (message, file = "feature") => {
    writeFileSync(join(cwd, file), message);
    run("add", file);
    run("commit", "-qm", message);
    return run("rev-parse", "HEAD");
  };
  const base = commit("init");
  commit(
    "feat(ui): 新增页面\n\n内部说明不公开\nChange: 页面支持导出\nImpact: 管理员可下载\nVerify: 打开页面\nDeploy: 更新配置",
  );
  const first = commit("fix: 修复布局");
  run("switch", "-qc", "topic");
  commit("ci: 验证 <img> @test", "other");
  run("switch", "-q", "main");
  run("merge", "--no-ff", "-qm", "Merge topic", "topic");
  const last = run("rev-parse", "HEAD");
  assert(update(first, last, cwd));
  assert(update(base, first, cwd));
  assert.equal(update(base, first, cwd), false);
  const doc = readFileSync(join(cwd, "CHANGELOG.md"), "utf8");
  assert.equal(doc.match(/^## 2026-12-29/gm).length, 2);
  assert.match(
    doc,
    /### 工程改进.*&lt;img&gt; &#64;test.*### 新增.*新增页面.*### 修复.*修复布局/s,
  );
  assert(!doc.includes("Merge topic"));
  assert(!doc.includes("内部说明不公开"));
  assert.match(
    doc,
    /变更内容.*页面支持导出.*使用影响.*管理员可下载.*验证方式.*打开页面.*部署注意事项.*更新配置/s,
  );
  assert.match(doc, /2026-12-29 01:00/);
  assert.match(doc, /1 个文件 · 新增 1 行 · 删除 1 行/);
  assert(doc.includes("/compare/" + base + "..." + first));
  const log = commit(doc, "CHANGELOG.md");
  assert.equal(update(last, log, cwd), false);
  assert.throws(() => update("--all", last, cwd));
});

test("shallow clones insert above markers in the previous tree", (t) => {
  const base = mkdtempSync(join(tmpdir(), "changelog-shallow-"));
  t.after(() => rmSync(base, { recursive: true, force: true }));
  const source = join(base, "source");
  const shallow = join(base, "shallow");
  mkdirSync(source);
  const sourceGit = (...args) => git(source, ...args);
  sourceGit("init", "-b", "main");
  sourceGit("config", "user.name", "Test");
  sourceGit("config", "user.email", "test@example.org");
  writeFileSync(join(source, "feature"), "one\n");
  sourceGit("add", "feature");
  sourceGit("commit", "-qm", "init");
  const delivered = sourceGit("rev-parse", "HEAD");
  writeFileSync(
    join(source, "CHANGELOG.md"),
    `# 变更日志\n\n<!-- push:${delivered} -->\n## old\n`,
  );
  sourceGit("add", "CHANGELOG.md");
  sourceGit("commit", "-qm", "docs: log");
  execFileSync("git", ["clone", "-q", "--depth", "1", `file://${source}`, shallow]);
  const shallowGit = (...args) => git(shallow, ...args);
  shallowGit("config", "user.name", "Test");
  shallowGit("config", "user.email", "test@example.org");
  shallowGit("switch", "-qc", "topic");
  writeFileSync(join(shallow, "feature"), "two\n");
  shallowGit("add", "feature");
  shallowGit("commit", "-qm", "feat: shallow merge");
  shallowGit("switch", "-q", "main");
  shallowGit("merge", "--ff-only", "-q", "topic");
  const after = shallowGit("rev-parse", "HEAD");
  assert.equal(update(shallowGit("rev-parse", "HEAD~1"), after, shallow), true);
  // Retain the old commit without reconnecting the shallow boundary.
  shallowGit("restore", "CHANGELOG.md");
  shallowGit("fetch", "-q", "--depth=1", "origin", delivered);
  shallowGit("cat-file", "-e", delivered);
  assert.equal(update(shallowGit("rev-parse", "HEAD~1"), after, shallow), true);
  const log = readFileSync(join(shallow, "CHANGELOG.md"), "utf8");
  assert.ok(log.indexOf(after) < log.indexOf(delivered));
  assert.match(
    readFileSync(join(shallow, "CHANGELOG.md"), "utf8"),
    /shallow merge/,
  );
});
