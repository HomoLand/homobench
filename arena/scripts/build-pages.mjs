import { writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const __dirname = dirname(fileURLToPath(import.meta.url));
const arenaDir = resolve(__dirname, "..");
const workerEntry = resolve(arenaDir, "..", "worker", "src", "index.ts");
const distDir = resolve(arenaDir, "dist");

await build({
  entryPoints: [workerEntry],
  bundle: true,
  minify: true,
  format: "esm",
  target: "es2022",
  platform: "neutral",
  outfile: resolve(distDir, "_worker.js"),
});

writeFileSync(
  resolve(distDir, "_routes.json"),
  JSON.stringify({ version: 1, include: ["/api/*"], exclude: [] }, null, 2) + "\n",
  "utf8",
);

console.log("Built Cloudflare Pages _worker.js and _routes.json in arena/dist/");
