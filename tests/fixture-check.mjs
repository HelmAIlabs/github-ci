import {
  appendFileSync,
  existsSync,
  readFileSync,
  writeFileSync,
} from "node:fs";

const expected = [
  "lint",
  "locale:check",
  "typecheck",
  "check",
  "test",
];
const step = process.argv[2];
const mode = process.argv[3];
const log = ".verify-order";
const allowed = new Set([...expected, "build", "build:ci"]);

if (!allowed.has(step)) {
  console.error(`Unexpected verification step: ${step}`);
  process.exit(1);
}

if (step === "lint") {
  writeFileSync(log, "");
} else if (!existsSync(log)) {
  console.error(`Verification started at ${step} instead of lint`);
  process.exit(1);
}

appendFileSync(log, `${step}\n`);

if (step === "build" && mode !== "fallback") {
  console.error("build ran even though build:ci is available");
  process.exit(1);
}

if (step === "build" || step === "build:ci") {
  const expectedLog = [...expected, step].join("\n");
  const actualLog = readFileSync(log, "utf8").trim();
  if (actualLog !== expectedLog) {
    console.error(`Unexpected verification order:\n${actualLog}`);
    process.exit(1);
  }
  console.log(`Verified ${step} after the required checks`);
}
