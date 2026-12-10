// Produce compressed variants next to the deployable Uno Q assets.
// Works the same under bash and Windows PowerShell/cmd.

import { readdirSync, readFileSync, writeFileSync, statSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";

const assetsDir = join(dirname(fileURLToPath(import.meta.url)), "../assets");
const exts = [".html", ".js", ".css", ".svg", ".json"];

let count = 0;
for (const name of readdirSync(assetsDir)) {
  if (name.endsWith(".gz")) continue;
  if (!exts.some((e) => name.endsWith(e))) continue;

  const file = join(assetsDir, name);
  if (!statSync(file).isFile()) continue;

  writeFileSync(file + ".gz", gzipSync(readFileSync(file), { level: 9 }));
  console.log("gzip ->", name + ".gz");
  count++;
}
console.log(`gzipped ${count} file(s)`);
