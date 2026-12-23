// Checks a published copy of the demo from the outside: the CSP, the headers, the caching rules
// and, with a folder, that every served file is the local one.
//   npm run check:live -- <url> [folder]
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { cspProblem } from "./csp.mjs";

const RETRY_FOR_MS = 60_000; // a new version can take a moment to appear
const RETRY_EVERY_MS = 5_000;
const REQUEST_TIMEOUT_MS = 15_000;

const SECURITY_HEADERS = {
  "strict-transport-security": /max-age=[1-9]/,
  "x-content-type-options": /^nosniff$/i,
  "x-frame-options": /^sameorigin$/i,
  "referrer-policy": /./,
};
const TYPES = {
  ".html": /^text\/html\b/,
  ".js": /^(text|application)\/javascript\b/,
  ".css": /^text\/css\b/,
};

async function get(url, redirect = "follow") {
  const response = await fetch(url, { redirect, signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
  return { status: response.status, headers: response.headers, body: Buffer.from(await response.arrayBuffer()) };
}

/** The expected value of a header, checked. Returns a problem or null. */
function headerProblem(headers, name, expected) {
  const value = headers.get(name);
  if (value === null) return `has no ${name} header`;
  return expected.test(value) ? null : `has an unexpected ${name}: ${value}`;
}

async function checkPage(site, report) {
  const { status, headers, body } = await get(site);
  if (status !== 200) {
    report("/", `answered ${status}`);
    return [];
  }
  const html = body.toString("utf8");
  report("/", headerProblem(headers, "content-type", TYPES[".html"]));
  report("/", cspProblem(html));
  for (const [name, expected] of Object.entries(SECURITY_HEADERS)) {
    report("/", headerProblem(headers, name, expected));
  }
  report("/", headerProblem(headers, "cache-control", /\bno-cache\b/));

  const assets = [...html.matchAll(/(?:src|href)="(?!data:)([^"]+)"/g)].map((match) => match[1]);
  if (assets.length === 0) report("/", "names no assets");
  return assets;
}

async function checkAsset(site, asset, report) {
  const { status, headers } = await get(new URL(asset, site));
  if (status !== 200) {
    report(asset, `answered ${status}`);
    return;
  }
  report(asset, headerProblem(headers, "content-type", TYPES[path.extname(asset)] ?? /./));
  report(asset, headerProblem(headers, "cache-control", /\bimmutable\b/));
}

async function checkRedirect(site, report) {
  // Browsers only use HTTPS for .dev names (HSTS preload), and workers.dev does not redirect.
  if (site.hostname.endsWith(".dev")) return;
  const plain = new URL(site);
  plain.protocol = "http:";
  const { status, headers } = await get(plain, "manual");
  const target = headers.get("location") ?? "";
  if (![301, 302, 307, 308].includes(status) || !target.startsWith("https://")) {
    report(plain.href, `does not redirect to https (answered ${status})`);
  }
}

/** A page in place of a 404 would hide a missing script, and could be cached for a year. */
async function checkUnknownPath(site, report) {
  const name = `assets/no-such-file-${Date.now()}.js`;
  const { status } = await get(new URL(name, site));
  if (status !== 404) report(name, `answered ${status}, not 404`);
}

/** Cloudflare reads _headers and must not serve it. */
async function checkHeadersFile(site, report) {
  const { status } = await get(new URL("_headers", site));
  if (status !== 404) report("_headers", `answered ${status}, not 404`);
}

async function checkFiles(site, folder, report) {
  const entries = await readdir(folder, { recursive: true, withFileTypes: true });
  const files = entries
    .filter((entry) => entry.isFile())
    .map((entry) => path.relative(folder, path.join(entry.parentPath, entry.name)))
    .filter((file) => file !== "_headers");
  if (!files.includes("index.html")) report(folder, "has no index.html, so it is not a build");
  await Promise.all(
    files.map(async (file) => {
      const name = file.split(path.sep).join("/");
      const local = await readFile(path.join(folder, file));
      const { status, body } = await get(new URL(name, site));
      if (status !== 200) report(name, `answered ${status}`);
      else if (!body.equals(local)) report(name, "is not the same as the local file");
    }),
  );
}

/** Every problem found in one pass. */
async function check(site, folder) {
  const problems = [];
  const report = (what, problem) => problem && problems.push(`${what} ${problem}`);
  const attempt = async (what, run) => {
    try {
      return await run();
    } catch (error) {
      report(what, `could not be checked: ${error.cause?.message || error.cause?.code || error.message}`);
      return undefined;
    }
  };
  const assets = (await attempt("/", () => checkPage(site, report))) ?? [];
  await Promise.all([
    ...assets.map((asset) => attempt(asset, () => checkAsset(site, asset, report))),
    attempt("the http:// address", () => checkRedirect(site, report)),
    attempt("an unknown path", () => checkUnknownPath(site, report)),
    folder && attempt("_headers", () => checkHeadersFile(site, report)),
    folder && attempt(folder, () => checkFiles(site, folder, report)),
  ]);
  return problems;
}

const [address, folder] = process.argv.slice(2);
if (!address || !URL.canParse(address)) {
  console.error("usage: npm run check:live -- <url> [folder]");
  process.exit(2);
}
const site = new URL(address.endsWith("/") ? address : `${address}/`);

const deadline = Date.now() + (folder ? RETRY_FOR_MS : 0);
let problems = await check(site, folder);
while (problems.length > 0 && Date.now() + RETRY_EVERY_MS < deadline) {
  console.log(`${problems.length} problem(s), trying again in ${RETRY_EVERY_MS / 1000} seconds`);
  await sleep(RETRY_EVERY_MS);
  problems = await check(site, folder);
}

if (problems.length > 0) {
  console.error(`check:live FAILED for ${site.href}\n${problems.map((p) => `  ${p}`).join("\n")}`);
  process.exit(1);
}
console.log(`check:live passed for ${site.href}${folder ? `, same files as ${folder}` : ""}`);
