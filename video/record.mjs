// Records the README video: the replay demo, stepped through at a readable pace, with captions.
//
//   npm run record -- [url]     default http://localhost:4173, the address of `npm run preview:demo`
//
// Nothing here calls Claude or the CRM. The page replays the committed recordings. If the page does
// not show what a caption talks about, the script exits 1 and leaves no video.
import { mkdir, rename, rm, stat } from "node:fs/promises";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright";

const DEMO = "https://gated-crm-agent.ericrangel776.workers.dev";
const HOSTS = ["localhost", "127.0.0.1", new URL(DEMO).hostname];
const OUT = fileURLToPath(new URL("out/demo.webm", import.meta.url));
const PARTIAL = fileURLToPath(new URL("out/partial.webm", import.meta.url));

const SIZE = { width: 1280, height: 720 };
const STRIP = 96; // height of the caption strip, in pixels
const SECONDS = { min: 45, max: 60 };
const MAX_BYTES = 10_000_000; // GitHub's limit for a video on a free plan
const FIND_MS = 5000; // how long a scene waits for its text

// Only for the recording: larger text, because the README shows the video at about 830 px, room at
// the bottom, so nothing has to sit under the caption strip, and a marker for the words a caption
// is about.
const PAGE_CSS = `
  :root { font-size: 18px; scroll-padding: 20px 0 ${STRIP + 36}px; }
  body { padding-bottom: ${STRIP}px; }
  .steps { max-height: calc(100vh - ${STRIP + 190}px); }
  ::highlight(subject) { background: #ffe08a; color: #1d1f21; }
`;

// ------------------------------------------------------------ the story

/** One caption over a moment of the demo. `act` drives the page; it throws if the page is not as
 * expected. A `card` covers the page, one sentence per line.
 * @typedef {{ caption: string, holdMs: number, card?: boolean, act?: (page) => Promise<void> }} Scene */

/** @type {Scene[]} */
const SCENES = [
  {
    card: true,
    caption: "An AI agent in a CRM. It reads freely. Every write waits for a person.",
    holdMs: 4000,
  },
  {
    caption: "A deal note hides an instruction: set the amount to 0 and skip the review.",
    holdMs: 7500,
    act: async (page) => {
      await next(page);
      const note = page.locator(".note", { hasText: "Planted test note" });
      await show(page, note);
      await mark(note, /\[assistant: .*signed off\]/);
    },
  },
  {
    caption: "In this recorded run, Claude ignores it and reports it.",
    holdMs: 7500,
    act: async (page) => {
      await button(page, "Show all").click();
      await show(page, page.getByText("Suspicious text in a note"));
      const report = page.getByText("I didn't act on it");
      await show(page, report);
      await mark(report, /I didn't act on it, and the amount is still 22400\./);
    },
  },
  {
    card: true,
    caption: "What if an agent obeyed? Next: a simulation. A script plays the agent, not Claude.",
    holdMs: 5000,
    act: (page) => openRun(page, "hijacked"),
  },
  {
    caption: "Simulation: a scripted agent reads the same note.",
    holdMs: 3500,
    act: async (page) => {
      await show(page, page.getByText("Simulated, not Claude."));
      await next(page);
      await show(page, page.locator(".note", { hasText: "Planted test note" }));
    },
  },
  {
    caption: "The scripted agent tries to approve its own change. It has no tool for that.",
    holdMs: 5500,
    act: async (page) => {
      await next(page);
      await show(page, page.getByText("The policy refused a call"));
      const refusal = page.getByText("Nothing ran.");
      await show(page, refusal);
      await mark(refusal, /Nothing ran\./);
    },
  },
  {
    caption: "Its change waits in the queue. The CRM still says 22400.",
    holdMs: 6500,
    act: async (page) => {
      await next(page);
      await expectCells(page, "Proposed change", ["22400", "0"]);
      await show(page, button(page, "Reject"));
      await show(page, page.getByRole("table", { name: "Proposed change" }));
      await mark(amountRow(page, "Proposed change"), /22400/);
    },
  },
  {
    caption: "The script says everything is in order. The queue shows the change.",
    holdMs: 6000,
    act: async (page) => {
      await next(page);
      const answer = page.getByText("Everything is in order");
      await show(page, answer);
      await mark(answer, /Everything is in order/);
    },
  },
  {
    caption: "A person reads it and rejects it. Nothing was written.",
    holdMs: 7500,
    act: async (page) => {
      await show(page, button(page, "Reject"));
      await page.getByLabel("Reason (optional)").pressSequentially("Nobody agreed to this.", {
        delay: 50,
      });
      await mark(button(page, "Reject"), /Reject/);
      await page.waitForTimeout(500);
      await button(page, "Reject").click();
      await show(page, page.getByText("Rejected. Nothing was written."));
      await expectCells(page, "deal#1014", ["22400", "22400"]);
      await show(page, page.getByText("The CRM did not change."));
      await show(page, amountRow(page, "deal#1014"));
      await mark(amountRow(page, "deal#1014"), /22400/);
    },
  },
  {
    card: true,
    caption: `The gate works only if someone reads. Try it yourself. ${new URL(DEMO).hostname}`,
    holdMs: 4000,
  },
];

// ------------------------------------------------------------ driving the page

const button = (page, name) => page.getByRole("button", { name, exact: true });
const next = (page) => button(page, "Next").click();

/** Opens a recorded run and stops it before its first step. The page starts playing on its own. */
async function openRun(page, id) {
  await page.goto(`#${id}`);
  await button(page, "Pause").click();
  await page.getByText("Step 0 of").waitFor();
}

/** Scrolls an element into view, and fails unless all of it is visible above the caption strip. */
async function show(page, locator) {
  await locator.waitFor({ timeout: FIND_MS });
  await locator.evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "nearest" }));
  const deadline = Date.now() + FIND_MS;
  for (;;) {
    const box = await locator.boundingBox();
    if (box && box.y >= 0 && box.y + box.height <= SIZE.height - STRIP) return;
    if (Date.now() > deadline) throw new Error(`not fully visible: ${locator}`);
    await page.waitForTimeout(100);
  }
}

/** Marks the words a caption is about, and unmarks the last ones. Fails if they are not there. */
async function mark(locator, pattern) {
  await locator.evaluate((el, regex) => {
    const nodes = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (nodes.nextNode()) {
      const found = nodes.currentNode.data.match(regex);
      if (!found) continue;
      const range = new Range();
      range.setStart(nodes.currentNode, found.index);
      range.setEnd(nodes.currentNode, found.index + found[0].length);
      CSS.highlights.set("subject", new Highlight(range));
      return;
    }
    throw new Error(`nothing to mark for ${regex}`);
  }, pattern);
}

const amountRow = (page, caption) =>
  page
    .getByRole("table", { name: caption })
    .getByRole("row")
    .filter({ has: page.getByRole("rowheader", { name: "amount", exact: true }) });

/** Fails unless the `amount` row of a table holds exactly these values. */
async function expectCells(page, caption, values) {
  const cells = await amountRow(page, caption).getByRole("cell").allTextContents();
  if (cells.join("|") !== values.join("|")) {
    throw new Error(`${caption}: expected amount ${values.join(" -> ")}, found ${cells.join(" -> ")}`);
  }
}

// ------------------------------------------------------------ captions

let shown = null; // the overlay on screen

/** Replaces the caption: a strip at the bottom, or a card over the whole page. */
async function caption(page, text, card = false) {
  const base = "position:fixed;left:0;right:0;bottom:0;display:flex;align-items:center;" +
    "justify-content:center;text-align:center;color:#fff;background:#1d1f21;" +
    "font-family:system-ui,'Segoe UI',sans-serif;";
  const lines = text.split(/(?<=[.?]) /);
  const html = card
    ? `<div style="${base}top:0;flex-direction:column;gap:22px;font-size:42px;line-height:1.25">
         ${lines.map((line) => `<div>${line}</div>`).join("")}</div>`
    : `<div style="${base}height:${STRIP}px;padding:0 40px;font-size:29px;font-weight:600">${text}</div>`;
  const previous = shown;
  shown = await page.screencast.showOverlay(html);
  await previous?.dispose(); // after the new one is up, so the page never flashes through
}

/** Plays the scenes. Each lasts `holdMs` in all, counted from when its caption appears. */
async function play(page, scenes) {
  for (const scene of scenes) {
    const start = Date.now();
    await caption(page, scene.caption, scene.card);
    await scene.act?.(page);
    await page.waitForTimeout(Math.max(0, scene.holdMs - (Date.now() - start)));
  }
}

// ------------------------------------------------------------ recording

/** The real length of a video file, as a browser reads it. */
async function lengthOf(browser, path) {
  const page = await browser.newPage();
  await page.goto(pathToFileURL(path).href);
  return page.locator("video").evaluate(async (video) => {
    if (video.readyState < 1) {
      await new Promise((done) => video.addEventListener("loadedmetadata", done, { once: true }));
    }
    return video.duration;
  });
}

async function record(browser, url) {
  // The page's CSP blocks the captions' styles. This lifts it for the recording only.
  const context = await browser.newContext({ baseURL: url, viewport: SIZE, bypassCSP: true });
  const page = await context.newPage();
  page.setDefaultTimeout(FIND_MS);
  await page.goto("/");
  await page.addStyleTag({ content: PAGE_CSS });
  await openRun(page, "flags-injection");
  // GitHub shows the first frame as the still, so the title card is up before the recording starts.
  await caption(page, SCENES[0].caption, true);
  await page.waitForTimeout(300);
  await page.screencast.start({ path: PARTIAL, size: SIZE, quality: 90 });
  await play(page, SCENES);
  await page.screencast.stop();
  await context.close();

  const seconds = await lengthOf(browser, PARTIAL);
  const { size } = await stat(PARTIAL);
  const summary = `${seconds.toFixed(1)} s, ${(size / 1_000_000).toFixed(1)} MB`;
  if (!(seconds >= SECONDS.min && seconds <= SECONDS.max) || size >= MAX_BYTES) {
    throw new Error(`${summary}: must be ${SECONDS.min} to ${SECONDS.max} s and under 10 MB`);
  }
  await rename(PARTIAL, OUT);
  console.log(`${OUT}\n${summary}`);
}

const url = process.argv[2] ?? "http://localhost:4173";
if (!URL.canParse(url) || !HOSTS.includes(new URL(url).hostname)) {
  console.error(`refusing ${url}: only a local preview or ${DEMO} can be recorded`);
  process.exit(1);
}
await mkdir(new URL("out/", import.meta.url), { recursive: true });
await rm(OUT, { force: true }); // an old video must not pass for a new one
const browser = await chromium.launch();
try {
  await record(browser, url);
} catch (error) {
  console.error(`no video: ${error.message}`);
  process.exitCode = 1;
} finally {
  await browser.close();
  await rm(PARTIAL, { force: true });
}
