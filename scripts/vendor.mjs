import { copyFile, mkdir } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const pkg = resolve(root, "node_modules/mediabunny");
const out = resolve(root, "src/mediabunny4python");

await mkdir(out, { recursive: true });
await copyFile(resolve(pkg, "dist/bundles/mediabunny.min.mjs"), resolve(out, "_mediabunny.mjs"));
await copyFile(resolve(pkg, "LICENSE"), resolve(out, "MEDIABUNNY-LICENSE"));
