/* SmartLang GitHub Pages backend adapter.
 *
 * Implements the same sample and compile contract as `web/server.py`, backed by static
 * `./bundle.json` and a Web Worker running Pyodide + Graphviz WASM (`./compiler-worker.js`).
 */
"use strict";

(function () {
  const MAX_SOURCE_BYTES = 256 * 1024;
  const encoder = new TextEncoder();

  let bundlePromise = null;
  let worker = null;
  let workerReady = null;
  let isReady = false;
  let nextId = 1;
  const pending = new Map();
  let statusHandler = null;

  function withResolvers() {
    if (typeof Promise.withResolvers === "function") return Promise.withResolvers();
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  }

  function loadBundle() {
    if (!bundlePromise) {
      bundlePromise = fetch("./bundle.json").then(async (response) => {
        if (!response.ok) {
          throw new Error("HTTP " + response.status + " while loading compiler bundle");
        }
        return response.json();
      }).catch((err) => {
        bundlePromise = null;
        throw new Error("Could not load compiler bundle: " + err.message, { cause: err });
      });
    }
    return bundlePromise;
  }

  function resetWorker(reason) {
    if (worker) {
      worker.terminate();
      worker = null;
    }
    workerReady = null;
    isReady = false;
    for (const [, deferred] of pending) {
      deferred.reject(new Error(reason));
    }
    pending.clear();
  }

  function sendToWorker(payload) {
    const id = nextId++;
    const deferred = withResolvers();
    pending.set(id, deferred);
    worker.postMessage({ ...payload, id: id });
    return deferred.promise;
  }

  function ensureWorker(onStatus) {
    if (onStatus) statusHandler = onStatus;
    if (workerReady) return workerReady;

    workerReady = (async () => {
      const bundle = await loadBundle();
      if (!worker) {
        worker = new Worker("./compiler-worker.js");
        worker.addEventListener("message", (event) => {
          const msg = event.data;
          if (!msg) return;
          if (msg.type === "status") {
            if (statusHandler) statusHandler(msg.message, false);
            return;
          }
          const deferred = pending.get(msg.id);
          if (!deferred) return;
          pending.delete(msg.id);
          if (msg.type === "error") {
            deferred.reject(new Error(msg.error || "Compiler worker error"));
          } else {
            deferred.resolve(msg.result);
          }
        });
        worker.addEventListener("error", (event) => {
          const detail = event && event.message ? event.message : "Compiler worker crashed";
          resetWorker(detail);
        });
      }
      await sendToWorker({ type: "init", pythonFiles: bundle.python });
      isReady = true;
    })().catch((err) => {
      resetWorker(err.message || "Failed to start compiler runtime");
      throw err;
    });

    return workerReady;
  }

  window.SMARTLANG_BACKEND = {
    defaultSample: "valid_program.sl",

    warmup(onStatus) {
      ensureWorker(onStatus).catch((err) => {
        if (onStatus) onStatus(String(err.message || err), true);
      });
    },

    async listSamples() {
      const bundle = await loadBundle();
      return { samples: Object.keys(bundle.samples).sort() };
    },

    async getSample(name) {
      const bundle = await loadBundle();
      if (!Object.prototype.hasOwnProperty.call(bundle.samples, name)) {
        throw new Error("HTTP 404: sample not found");
      }
      return { name: name, source: bundle.samples[name] };
    },

    async compile(source, onStatus) {
      const bytes = encoder.encode(source).byteLength;
      if (bytes > MAX_SOURCE_BYTES) {
        throw new Error("Source is larger than " + (MAX_SOURCE_BYTES / 1024) + " KB");
      }
      if (onStatus && !isReady) {
        onStatus("Loading Python runtime (Pyodide)\u2026");
      }
      await ensureWorker(onStatus);
      if (onStatus) onStatus("Compiling\u2026");
      return sendToWorker({ type: "compile", source: source });
    },
  };
})();
