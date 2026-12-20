// Browser integration runner. Serves the local pyjs 7 and Pyodide npm packages
// from the repository's root node_modules, copies src/mediabunny4python
// (Python sources plus the vendored _mediabunny.mjs) into each runtime's
// purelib, and runs tests/browser/script.py on both.
//
//   node tests/browser/run.cjs            # both runtimes
//   node tests/browser/run.cjs pyodide    # one runtime (debug)

const http = require("http");
const fs = require("fs");
const path = require("path");

// playwright comes from the pixi environment (lib/node_modules), not npm.
function loadPlaywright() {
  try {
    return require("playwright");
  } catch (err) {
    const conda = process.env.CONDA_PREFIX;
    if (conda) return require(path.join(conda, "lib", "node_modules", "playwright"));
    throw err;
  }
}
const { chromium } = loadPlaywright();

const REPO_ROOT = path.resolve(__dirname, "../..");
const SRC_DIR = path.join(REPO_ROOT, "src", "mediabunny4python");
const SCRIPT_PATH = path.join(__dirname, "script.py");
const NODE_MODULES = path.join(REPO_ROOT, "node_modules");
const PYJS_DIR = path.join(NODE_MODULES, "@derthorsten", "pyjs");
const PYODIDE_DIR = path.join(NODE_MODULES, "pyodide");

const MIME = {
  ".js": "text/javascript",
  ".mjs": "text/javascript",
  ".wasm": "application/wasm",
  ".json": "application/json",
  ".html": "text/html",
  ".css": "text/css",
  ".txt": "text/plain",
  ".zip": "application/zip",
  ".map": "application/json",
};

const RUNTIMES = {
  pyjs: {
    dir: PYJS_DIR,
    prefix: "/npm/",
    factory: "createPyjs",
    init: `import { initializePyjsRuntime } from "/npm/dist/index.js";
globalThis.createPyjs = () =>
  initializePyjsRuntime({
    cache: false,
    // the npm package's own assets/ dir, served below: never the CDN
    assetsUrl: "/npm/assets/",
    cdnFallback: false,
    print: (line) => console.log(line),
    printErr: (line) => console.error(line),
  });`,
  },
  pyodide: {
    dir: PYODIDE_DIR,
    prefix: "/pyodide/",
    factory: "createPyodide",
    init: `import { loadPyodide } from "/pyodide/pyodide.mjs";
globalThis.createPyodide = () =>
  loadPyodide({
    indexURL: "/pyodide/",
    stdout: (line) => console.log(line),
    stderr: (line) => console.error(line),
  });`,
  },
};

function indexHtml(name) {
  return `<!doctype html>
<html>
<head><meta charset="utf-8"><title>mediabunny4python (${name})</title></head>
<body>
<canvas id="c" width="8" height="6"></canvas>
<script type="module">
${RUNTIMES[name].init}
</script>
</body>
</html>
`;
}

function collectFiles(dir, prefix = "") {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__pycache__") continue;
    const full = path.join(dir, entry.name);
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    if (entry.isDirectory()) {
      out.push(...collectFiles(full, rel));
    } else if (entry.name.endsWith(".py") || entry.name.endsWith(".mjs")) {
      // The vendored ES module must land next to the Python sources so
      // importlib.resources finds it.
      out.push({ rel, content: fs.readFileSync(full, "utf8") });
    }
  }
  return out;
}

function startServer() {
  const server = http.createServer((req, res) => {
    const [rawPath, query = ""] = (req.url || "/").split("?");
    const urlPath = decodeURIComponent(rawPath);
    if (urlPath === "/" || urlPath === "/index.html") {
      const name = new URLSearchParams(query).get("runtime");
      if (!RUNTIMES[name]) {
        res.writeHead(400);
        res.end("unknown runtime");
        return;
      }
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      res.end(indexHtml(name));
      return;
    }
    for (const runtime of Object.values(RUNTIMES)) {
      if (!urlPath.startsWith(runtime.prefix)) continue;
      const rel = urlPath.slice(runtime.prefix.length);
      const target = path.resolve(runtime.dir, rel);
      if (!target.startsWith(runtime.dir + path.sep) && target !== runtime.dir) {
        res.writeHead(403);
        res.end("forbidden");
        return;
      }
      fs.readFile(target, (err, data) => {
        if (err) {
          res.writeHead(404);
          res.end("not found");
          return;
        }
        res.writeHead(200, {
          "Content-Type": MIME[path.extname(target)] || "application/octet-stream",
          "Cache-Control": "no-cache",
        });
        res.end(data);
      });
      return;
    }
    res.writeHead(404);
    res.end("not found");
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      resolve({ server, port: server.address().port });
    });
  });
}

// Boots the runtime, installs the package sources into its purelib, runs the
// suite. Identical for both runtimes: both expose runPythonAsync/FS.
async function runRuntime(browser, port, name, files, script) {
  const runtime = RUNTIMES[name];
  const page = await browser.newPage();
  const consoleLines = [];
  const pageErrors = [];
  const prefix = `[${name}]`;
  try {
    page.setDefaultTimeout(180000);
    // Local-only: both npm packages are served below; anything else is a bug.
    const blocked = [];
    await page.route("**/*", (route) => {
      const url = route.request().url();
      if (url.startsWith(`http://127.0.0.1:${port}/`)) return route.continue();
      blocked.push(url);
      return route.abort("blockedbyclient");
    });
    page.on("console", (msg) => {
      const text = msg.text();
      consoleLines.push(text);
      console.log(`${prefix} [page ${msg.type()}] ${text}`);
    });
    page.on("pageerror", (err) => {
      pageErrors.push(String(err));
      console.error(`${prefix} [pageerror] ${err}`);
    });
    await page.goto(`http://127.0.0.1:${port}/?runtime=${name}`, {
      waitUntil: "domcontentloaded",
    });
    await page.waitForFunction(
      (factory) => typeof globalThis[factory] === "function",
      runtime.factory
    );
    const info = await page.evaluate(
      async ({ factory, files, script, name }) => {
        const runtime = await globalThis[factory]();
        const purelib = JSON.parse(
          String(
            await runtime.runPythonAsync(
              [
                "import json, sys, sysconfig",
                "_p = sysconfig.get_path('purelib')",
                "sys.path.insert(0, _p) if _p not in sys.path else None",
                "json.dumps(_p)",
              ].join("\n")
            )
          )
        );
        if (!runtime.FS || typeof runtime.FS.mkdirTree !== "function") {
          throw new Error("runtime has no Emscripten FS; cannot install package");
        }
        const encoder = new TextEncoder();
        const base = purelib + "/mediabunny4python";
        runtime.FS.mkdirTree(base);
        for (const file of files) {
          const target = base + "/" + file.rel;
          const slash = target.lastIndexOf("/");
          if (slash > 0) runtime.FS.mkdirTree(target.slice(0, slash));
          runtime.FS.writeFile(target, encoder.encode(file.content));
        }
        // The suite asserts it is running on the runtime this page booted.
        const value = await runtime.runPythonAsync(
          `EXPECTED_RUNTIME = ${JSON.stringify(name)}\n` + script
        );
        return { purelib, value: value === undefined ? null : String(value) };
      },
      { factory: runtime.factory, files, script, name }
    );
    console.log(`${prefix} [runner] purelib=${info.purelib}`);
    const reported = consoleLines
      .filter((line) => line.startsWith("RUNTIME:"))
      .map((line) => line.slice("RUNTIME:".length).trim());
    console.log(`${prefix} [runner] suite reports runtime=${reported.join(",") || "none"}`);
    const resultLines = consoleLines.filter((line) => line.startsWith("RESULT:"));
    const parsed = resultLines.length
      ? JSON.parse(resultLines[resultLines.length - 1].slice("RESULT:".length))
      : null;
    if (blocked.length) {
      console.error(`${prefix} [runner] blocked external requests: ${blocked.join(", ")}`);
    }
    const pass =
      parsed !== null &&
      parsed.ok === true &&
      parsed.tests >= 7 &&
      reported.length === 1 &&
      reported[0] === name &&
      pageErrors.length === 0 &&
      blocked.length === 0;
    if (pass) {
      console.log(`${prefix} [runner] PASS tests=${parsed.tests}`);
    } else {
      console.error(
        `${prefix} [runner] FAIL result=${JSON.stringify(parsed)} pageErrors=${pageErrors.length}`
      );
      consoleLines.forEach((line) => console.error(`${prefix} [console] ${line}`));
    }
    return { name, pass, parsed, pageErrors };
  } catch (err) {
    console.error(`${prefix} [runner] error:`, err);
    consoleLines.forEach((line) => console.error(`${prefix} [console] ${line}`));
    return { name, pass: false, parsed: null, pageErrors: [...pageErrors, String(err)] };
  } finally {
    await page.close();
  }
}

async function main() {
  const requested = process.argv.slice(2).filter((arg) => !arg.startsWith("-"));
  const names = requested.length ? requested : Object.keys(RUNTIMES);
  for (const name of names) {
    if (!RUNTIMES[name]) {
      console.error(`[runner] unknown runtime ${name}; use ${Object.keys(RUNTIMES)}`);
      process.exit(2);
    }
    if (!fs.existsSync(RUNTIMES[name].dir)) {
      console.error(
        `[runner] missing ${name} package at ${RUNTIMES[name].dir}; run: npm ci`
      );
      process.exit(2);
    }
  }
  const files = collectFiles(SRC_DIR);
  if (!files.some((file) => file.rel.endsWith(".mjs"))) {
    console.error(
      `[runner] ${SRC_DIR} has no vendored MediaBunny bundle; run: node scripts/vendor.mjs`
    );
    process.exit(2);
  }
  const script = fs.readFileSync(SCRIPT_PATH, "utf8");
  const { server, port } = await startServer();
  const results = [];
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
    for (const name of names) {
      results.push(await runRuntime(browser, port, name, files, script));
    }
  } catch (err) {
    console.error("[runner] error:", err);
    results.push({ name: "browser", pass: false });
  } finally {
    if (browser) await browser.close();
    server.close();
  }
  console.log(
    "[runner] summary " +
      results.map((r) => `${r.name}=${r.pass ? "PASS" : "FAIL"}`).join(" ")
  );
  process.exitCode = results.length > 0 && results.every((r) => r.pass) ? 0 : 1;
}

main();
