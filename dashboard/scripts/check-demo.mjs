// Proves that the demo build cannot call anything: builds both modes, then searches the output.
//   npm run check:demo
import { spawn } from "node:child_process";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { cspProblem } from "./csp.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FORBIDDEN = ["/approvals", "X-Approver", "api.anthropic.com", "sk-ant"];

function build(mode) {
  return new Promise((resolve, reject) => {
    const vite = path.join(root, "node_modules", "vite", "bin", "vite.js");
    const child = spawn(process.execPath, [vite, "build", "--mode", mode, "--logLevel", "warn"], {
      cwd: root,
      stdio: "inherit",
    });
    child.on("error", reject);
    child.on("exit", (code) =>
      code === 0 ? resolve() : reject(new Error(`the ${mode} build failed (exit ${code})`)),
    );
  });
}

/** [{ name, text }] for every file of a build. */
async function read(mode) {
  const dir = path.join(root, "dist", mode);
  const entries = await readdir(dir, { recursive: true, withFileTypes: true });
  return Promise.all(
    entries
      .filter((entry) => entry.isFile())
      .map(async (entry) => {
        const file = path.join(entry.parentPath, entry.name);
        return { name: path.relative(root, file), text: await readFile(file, "utf8") };
      }),
  );
}

await Promise.all([build("live"), build("demo")]);
const [live, demo] = await Promise.all([read("live"), read("demo")]);
const problems = [];

const page = demo.find(({ name }) => path.basename(name) === "index.html");
const csp = cspProblem(page?.text ?? "");
if (csp) problems.push(`dist/demo/index.html ${csp}`);

const hasHeaders = (files) => files.some(({ name }) => path.basename(name) === "_headers");
if (!hasHeaders(demo)) problems.push("dist/demo has no _headers, so the site would lose its headers");
if (hasHeaders(live)) problems.push("dist/live has a _headers, which belongs to the demo only");

for (const { name, text } of demo) {
  for (const word of FORBIDDEN) if (text.includes(word)) problems.push(`${name} contains ${word}`);
}
if (!live.some(({ text }) => text.includes("X-Approver"))) {
  problems.push("X-Approver is not in dist/live, so this search cannot be trusted");
}

if (problems.length > 0) {
  console.error(`check:demo FAILED\n${problems.map((p) => `  ${p}`).join("\n")}`);
  process.exit(1);
}
console.log(`check:demo passed: ${demo.length} files, CSP and _headers present, no API client, no key`);
