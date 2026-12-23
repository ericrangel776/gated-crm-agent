// Proves that the demo build cannot call anything: builds both modes, then searches the output.
//   npm run check:demo
import { spawn } from "node:child_process";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FORBIDDEN = ["/approvals", "X-Approver", "api.anthropic.com", "sk-ant"];
const CSP = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' data:",
  "connect-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
];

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

/** The policy in the page's CSP meta tag, as a list of directives, or null. */
function cspOf(html) {
  const tag = html.match(/<meta http-equiv="Content-Security-Policy" content="([^"]*)"/);
  return tag && tag[1].replaceAll("&#39;", "'").split(/;\s*/);
}

await Promise.all([build("live"), build("demo")]);
const [live, demo] = await Promise.all([read("live"), read("demo")]);
const problems = [];

const page = demo.find(({ name }) => path.basename(name) === "index.html");
const csp = page && cspOf(page.text);
if (!csp) {
  problems.push("dist/demo/index.html has no CSP meta tag");
} else if (csp.length !== CSP.length || CSP.some((directive) => !csp.includes(directive))) {
  problems.push(`the demo CSP is not the expected one: ${csp.join("; ")}`);
} else if (page.text.indexOf("Content-Security-Policy") > page.text.indexOf("<script")) {
  problems.push("the CSP comes after a script, so it does not cover it");
}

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
console.log(`check:demo passed: ${demo.length} files, CSP present, no API client, no key`);
