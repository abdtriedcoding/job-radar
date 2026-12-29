import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const builtPath = path.join(__dirname, "..", "dist", "index.html");
const targetPath = path.join(__dirname, "..", "..", "job_radar", "templates", "dashboard.html");

let html = fs.readFileSync(builtPath, "utf8");
const bootstrap = `<script>window.__JR_IS_STATIC__ = __IS_STATIC__; window.__JR_INITIAL_STATE__ = __INITIAL_STATE__;</script>`;
if (!html.includes("= __INITIAL_STATE__;")) {
  const idx = html.indexOf("<head>");
  if (idx === -1) throw new Error("Missing <head> tag in built index.html");
  html = html.slice(0, idx + 6) + "\n    " + bootstrap + html.slice(idx + 6);
}
fs.writeFileSync(targetPath, html, "utf8");
console.log(`Synced single-file template -> ${targetPath} (${(Buffer.byteLength(html, "utf8") / 1024).toFixed(1)} KB)`);
