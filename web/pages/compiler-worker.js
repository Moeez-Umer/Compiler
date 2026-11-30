/* SmartLang GitHub Pages compiler worker.
 *
 * Runs the exact Python compiler (`src/` + `web/api.py`) inside Pyodide (CPython in WebAssembly)
 * and renders Graphviz DOT parse trees to SVG using @viz-js/viz (Graphviz in WebAssembly).
 */
"use strict";

const PYODIDE_BASE = "https://cdn.jsdelivr.net/pyodide/v0.27.5/full/";
const VIZ_SCRIPT = "https://cdn.jsdelivr.net/npm/@viz-js/viz@3.11.0/lib/viz-standalone.js";

const BRIDGE_PYTHON = `
import json
import sys
import time

if "/smartlang" not in sys.path:
    sys.path.insert(0, "/smartlang")

from src.main import build_sections, run_pipeline
from src.tree_export import tree_to_dot
from web.api import BOM, MAX_SVG_NODES, build_result, count_nodes, recursion_result


def compile_for_pages(source: str) -> str:
    started = time.perf_counter()
    if source.startswith(BOM):
        source = source[1:]
    dot_source = None
    dot_note = None
    try:
        compiled = run_pipeline(source)
        sections, tree_ok = build_sections(compiled, set())
        result = build_result(compiled, sections, tree_ok, with_svg=False)
        if not tree_ok:
            dot_note = "Tree is nested too deeply to draw; nothing to show."
        else:
            nodes = count_nodes(compiled.tree)
            if nodes > MAX_SVG_NODES:
                dot_note = (
                    f"Tree has {nodes} nodes, more than the {MAX_SVG_NODES} drawn as SVG; "
                    "use the Text view."
                )
            else:
                try:
                    dot_source = tree_to_dot(compiled.tree)
                    dot_note = None
                except RecursionError:
                    dot_note = "Tree is nested too deeply to draw; use the Text view."
    except RecursionError:
        result = recursion_result()
        dot_note = result["tree_note"]
    result["tree_note"] = dot_note
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return json.dumps({"result": result, "dot": dot_source})
`;

let pyodide = null;
let compileFn = null;
let vizInstance = null;
let vizError = null;
let initPromise = null;

function ensureDir(fs, path) {
  const parts = path.split("/").filter(Boolean);
  let current = "";
  for (const part of parts) {
    current += "/" + part;
    try {
      fs.mkdir(current);
    } catch (err) {
      if (!err || err.errno !== 20) {
        // errno 20 is EEXIST; verify directory exists before ignoring
        try {
          fs.stat(current);
        } catch (_statErr) {
          throw err;
        }
      }
    }
  }
}

function writePythonFiles(py, files) {
  ensureDir(py.FS, "/smartlang");
  for (const [relPath, content] of Object.entries(files)) {
    const fullPath = "/smartlang/" + relPath;
    const slash = fullPath.lastIndexOf("/");
    if (slash > 0) ensureDir(py.FS, fullPath.slice(0, slash));
    py.FS.writeFile(fullPath, content, { encoding: "utf8" });
  }
}

async function initRuntime(pythonFiles) {
  self.postMessage({ type: "status", message: "Loading Python runtime (Pyodide)\u2026" });
  importScripts(PYODIDE_BASE + "pyodide.js");

  const vizPromise = (async () => {
    try {
      importScripts(VIZ_SCRIPT);
      return await self.Viz.instance();
    } catch (err) {
      vizError = "Graphviz WASM unavailable; use the Text view.";
      return null;
    }
  })();

  pyodide = await self.loadPyodide({ indexURL: PYODIDE_BASE });
  writePythonFiles(pyodide, pythonFiles);
  pyodide.runPython(BRIDGE_PYTHON);
  compileFn = pyodide.globals.get("compile_for_pages");
  vizInstance = await vizPromise;
  self.postMessage({ type: "status", message: "Python runtime ready" });
}

function runCompile(source) {
  const rawJson = compileFn(source);
  const payload = JSON.parse(rawJson);
  const result = payload.result;
  if (payload.dot) {
    if (vizInstance) {
      try {
        const rawSvg = vizInstance.renderString(payload.dot, { format: "svg" });
        const start = rawSvg.indexOf("<svg");
        if (start >= 0) {
          result.tree_svg = rawSvg.slice(start);
          result.tree_note = null;
        } else {
          result.tree_note = "Graphviz returned no SVG; use the Text view.";
        }
      } catch (err) {
        result.tree_note = "Graphviz could not draw the tree; use the Text view.";
      }
    } else {
      result.tree_note = vizError || "Graphviz WASM unavailable; use the Text view.";
    }
  }
  return result;
}

self.addEventListener("message", async (event) => {
  const msg = event.data;
  if (!msg || typeof msg !== "object") return;

  if (msg.type === "init") {
    try {
      if (!initPromise) initPromise = initRuntime(msg.pythonFiles);
      await initPromise;
      self.postMessage({ type: "ready", id: msg.id });
    } catch (err) {
      initPromise = null;
      self.postMessage({
        type: "error",
        id: msg.id,
        error: "Failed to load Python runtime: " + String(err && err.message ? err.message : err),
      });
    }
    return;
  }

  if (msg.type === "compile") {
    try {
      if (!initPromise) {
        throw new Error("Compiler runtime was not initialized");
      }
      await initPromise;
      const result = runCompile(msg.source);
      self.postMessage({ type: "result", id: msg.id, result: result });
    } catch (err) {
      self.postMessage({
        type: "error",
        id: msg.id,
        error: String(err && err.message ? err.message : err),
      });
    }
  }
});
