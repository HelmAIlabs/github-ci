import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { update } from "./changelog.mjs";

test("fast-forward, merge, reverse delivery, duplicate and log-only pushes", (t) => {
  const cwd = mkdtempSync(join(tmpdir(), "changelog-"));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  const git = (...args) =>
    execFileSync("git", args, {
      cwd,
      encoding: "utf8",
      env: { ...process.env, GIT_COMMITTER_DATE: "2026-12-28T17:00:00Z" },
    }).trim();
  git("init", "-b", "main");
  git("config", "user.name", "Test");
  git("config", "user.email", "test@example.org");
  const commit = (msg, file = "feature") => {
    writeFileSync(join(cwd, file), msg);
    git("add", file);
    git("commit", "-qm", msg);
    return git("rev-parse", "HEAD");
  };
  const base = commit("init");
  commit(
    "feat(ui): 新增页面\n\n内部说明不公开\nChange: 页面支持导出\nImpact: 管理员可下载\nVerify: 打开页面\nDeploy: 更新配置",
  );
  const first = commit("fix: 修复布局");
  git("switch", "-qc", "topic");
  commit("ci: 验证 <img> @test", "other");
  git("switch", "-q", "main");
  git("merge", "--no-ff", "-qm", "Merge topic", "topic");
  const last = git("rev-parse", "HEAD");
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
