// Puts the start page into an app, with that app's settings.
//
//   node clients/tools/prepare.mjs <staff|patient> <folder>
//
// Reads clients/app.config.json. HMS_SERVER_URL, when set, is the address the app starts
// with, so one build can be made per hospital or per deployment without editing the file.
import { copyFileSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const clients = resolve(here, "..");
const root = resolve(clients, "..");
const [variant, target] = process.argv.slice(2);
const colours = { staff: "#0f766e", patient: "#0369a1" };

if (!colours[variant] || !target) {
  console.error("Usage: node clients/tools/prepare.mjs <staff|patient> <folder>");
  process.exit(1);
}

const config = JSON.parse(readFileSync(join(clients, "app.config.json"), "utf8"));
const out = resolve(process.cwd(), target);
mkdirSync(out, { recursive: true });

const start = join(clients, "shared", "start");
for (const name of readdirSync(start)) copyFileSync(join(start, name), join(out, name));
copyFileSync(join(root, "static", "icons", `${variant}-192.png`), join(out, "icon.png"));

const settings = {
  variant,
  name: config.names[variant],
  server: (process.env.HMS_SERVER_URL || config.server || "").replace(/\/+$/, ""),
  colour: colours[variant],
};
writeFileSync(join(out, "config.js"), `window.HMS_APP = ${JSON.stringify(settings, null, 2)};\n`);
console.log(`Start page for the ${variant} app in ${out}${settings.server ? `, starting at ${settings.server}` : ""}.`);
