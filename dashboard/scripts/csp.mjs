// The demo's content security policy, and how to check a page for it. Used by check-demo.mjs (the
// build) and check-live.mjs (a published copy).
const CSP = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' data:",
  "connect-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
];

/** The policy in the page's CSP meta tag, as a list of directives, or null. */
function cspOf(html) {
  const tag = html.match(/<meta http-equiv="Content-Security-Policy" content="([^"]*)"/);
  return tag && tag[1].replaceAll("&#39;", "'").split(/;\s*/);
}

/** What is wrong with the page's CSP, or null if it is the expected one. */
export function cspProblem(html) {
  const csp = cspOf(html);
  if (!csp) return "has no CSP meta tag";
  if (csp.length !== CSP.length || CSP.some((directive) => !csp.includes(directive))) {
    return `has a CSP that is not the expected one: ${csp.join("; ")}`;
  }
  if (html.indexOf("Content-Security-Policy") > html.indexOf("<script")) {
    return "has its CSP after a script, so it does not cover it";
  }
  return null;
}
