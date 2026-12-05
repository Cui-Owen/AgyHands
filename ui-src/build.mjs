// Build the self-contained MCP App: bundle app.mjs (IIFE) + styles.css into ../ui/dashboard.html.
// Usage (inside ui-src/): npm install && node build.mjs
import { build } from "esbuild";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const outFile = resolve(here, "..", "ui", "dashboard.html");

const result = await build({
  entryPoints: [resolve(here, "app.mjs")],
  bundle: true,
  format: "iife",
  platform: "browser",
  target: ["es2020", "chrome100", "safari15"],
  minify: true,
  legalComments: "none",
  charset: "utf8",
  write: false,
  logLevel: "warning",
});

const js = result.outputFiles[0].text.replace(/<\/(script)/gi, "<\\/$1");
const css = (await readFile(resolve(here, "styles.css"), "utf8")).replace(/<\/(style)/gi, "<\\/$1");

const html = `<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AgyHands Dashboard</title>
<style>${css}</style>
</head>
<body>
<main id="app" aria-live="polite"></main>
<script>${js}</script>
</body>
</html>
`;

// Guard: the bundle must load nothing external (host CSP is default-src 'none').
// (Inert URL strings inside library code, e.g. error-message links, are not fetched.)
const forbidden = [
  [html, /<script[^>]+\bsrc\s*=/i],
  [html, /<link[^>]+\bhref\s*=/i],
  [css, /@import\s/i],
  [css, /url\(\s*["']?(?:https?:)?\/\//i],
  [js, /\bimport\s*\(\s*["'`]https?:/i],
];
for (const [text, re] of forbidden) {
  if (re.test(text)) {
    console.error(`Build rejected: external resource reference matched ${re}`);
    process.exit(1);
  }
}

await mkdir(dirname(outFile), { recursive: true });
await writeFile(outFile, html, "utf8");
console.log(`Wrote ${outFile} (${(Buffer.byteLength(html) / 1024).toFixed(1)} KiB)`);
