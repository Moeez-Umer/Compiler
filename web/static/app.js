/* SmartLang web front-end (Phase 10). Vanilla JavaScript, no libraries, no network beyond
 * this local server. Every piece of compiler output is inserted with textContent or
 * createElement (never raw HTML injection), and styles are set through element.style (CSSOM),
 * so the strict Content-Security-Policy of the server holds. */
"use strict";

(function () {
  const STAGES = ["lexer", "parser", "semantic", "tac"];
  const STAGE_KIND = { lexer: "Lexical", parser: "Syntax", semantic: "Semantic" };
  const EDITOR_PAD = 8;           // px, the textarea's top padding (style.css .code)

  const state = {
    raw: null,          // exact text of the loaded file or sample (CRLF kept)
    rawShown: null,     // the same text after the textarea normalised its newlines
    result: null,
    svgUrl: null,
    zoom: 1, panX: 0, panY: 0, needsFit: false,
    runSeq: 0,
  };

  function $(id) {
    return document.getElementById(id);
  }

  /** Create an element with an optional class and text (text is never parsed as HTML). */
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // ------------------------------------------------------------------ editor

  function lineHeight() {
    return parseFloat(getComputedStyle($("source")).lineHeight) || 20;
  }

  /** Rebuild the line numbers when the number of lines changes. */
  function updateGutter() {
    const gutter = $("gutter");
    const lines = $("source").value.split("\n").length;
    if (gutter.childElementCount !== lines + 1) {
      const frag = document.createDocumentFragment();
      for (let i = 1; i <= lines; i++) frag.appendChild(el("div", "", String(i)));
      frag.appendChild(el("div", "", ""));   // spare row so the gutter can scroll as far as the text
      gutter.replaceChildren(frag);
    }
    markGutterLines();
    syncScroll();
  }

  /** Mark lines that have errors in the last result. */
  function markGutterLines() {
    const errorLines = new Set((state.result ? state.result.errors : []).map((e) => e.line));
    const rows = $("gutter").children;
    for (let i = 0; i < rows.length; i++) rows[i].classList.toggle("marked", errorLines.has(i + 1));
  }

  function syncScroll() {
    const source = $("source");
    $("gutter").scrollTop = source.scrollTop;
    placeBand();
  }

  /** Position the yellow line band over the highlighted line (CSSOM, not a style attribute). */
  function placeBand() {
    const band = $("line-band");
    const line = Number(band.dataset.line || 0);
    if (!line) return;
    const top = EDITOR_PAD + (line - 1) * lineHeight() - $("source").scrollTop;
    band.style.transform = "translateY(" + top + "px)";
  }

  /** Highlight `line` in the editor, scroll to it and put the caret at `col`. */
  function highlightLine(line, col) {
    const source = $("source");
    const lines = source.value.split("\n");
    const index = Math.min(Math.max(line, 1), lines.length) - 1;
    let offset = 0;
    for (let i = 0; i < index; i++) offset += lines[i].length + 1;
    const caret = offset + Math.min(Math.max((col || 1) - 1, 0), lines[index].length);
    source.focus({ preventScroll: true });
    source.setSelectionRange(caret, caret);
    source.scrollTop = Math.max(0, index * lineHeight() - source.clientHeight / 3);
    const band = $("line-band");
    band.dataset.line = String(index + 1);
    band.hidden = false;
    syncScroll();
  }

  function clearBand() {
    const band = $("line-band");
    band.hidden = true;
    band.dataset.line = "";
  }

  /** Put new text in the editor and remember the exact original (newlines included). */
  function setSource(text, label, warning) {
    const source = $("source");
    source.value = text;
    state.raw = text;
    state.rawShown = source.value;
    const crlf = text.indexOf("\r") >= 0 ? " (CR/LF line endings kept)" : "";
    $("file-name").textContent = label ? label + crlf : "";
    showWarning(warning);
    clearBand();
    source.scrollTop = 0;
    updateGutter();
  }

  /** The text to compile: the untouched original if the editor was not edited (keeps \r\n). */
  function currentSource() {
    const value = $("source").value;
    return state.raw !== null && value === state.rawShown ? state.raw : value;
  }

  function showWarning(message) {
    const box = $("file-warning");
    box.textContent = message || "";
    box.hidden = !message;
  }

  function onEditorInput() {
    if ($("source").value !== state.rawShown) {
      showWarning("");       // the warning was about the file; the editor text is now the user's
      $("file-name").textContent = "";
    }
    clearBand();
    updateGutter();
  }

  // ------------------------------------------------------------------ files and samples

  /** Decode a file like the CLI: strict UTF-8 (CRLF and BOM kept); warn if it is not UTF-8. */
  async function readFile(file) {
    const bytes = await file.arrayBuffer();
    try {
      const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
      const warn = text.indexOf("\uFFFD") >= 0
        ? "Warning: '" + file.name + "' contains U+FFFD replacement characters. If the file is " +
          "not valid UTF-8, python src/main.py exits with code 2."
        : "";
      setSource(text, file.name, warn);
    } catch (err) {
      const text = new TextDecoder("utf-8", { ignoreBOM: true }).decode(bytes);
      setSource(text, file.name, "Warning: '" + file.name + "' is not valid UTF-8 (invalid bytes " +
        "are shown as \uFFFD). The CLI would refuse this file: python src/main.py exits with code 2 " +
        "(cannot read). The page compiles the replaced text only as a preview.");
    }
    run();
  }

  const backend = window.SMARTLANG_BACKEND || {
    listSamples: () => fetchJson("/api/samples"),
    getSample: (name) => fetchJson("/api/samples/" + encodeURIComponent(name)),
    compile: (source) => fetchJson("/api/compile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: source }),
    }),
  };

  async function loadSamples() {
    const reply = await backend.listSamples();
    const select = $("samples");
    for (const name of reply.samples) select.appendChild(new Option(name, name));
  }

  async function loadSample(name) {
    const reply = await backend.getSample(name);
    setSource(reply.source, "samples/" + reply.name, "");
    $("samples").value = reply.name;
    await run();
  }

  async function fetchJson(url, options) {
    const response = await fetch(url, options);
    let data = null;
    try {
      data = await response.json();
    } catch (err) {
      throw new Error("HTTP " + response.status + " (reply is not JSON)");
    }
    if (!response.ok) throw new Error("HTTP " + response.status + ": " + (data.error || "error"));
    return data;
  }

  // ------------------------------------------------------------------ run

  async function run() {
    const seq = ++state.runSeq;
    $("run-btn").disabled = true;
    document.body.dataset.runState = "running";
    setStatusMessage("Compiling\u2026", false);
    try {
      const result = await backend.compile(currentSource(), (msg) => {
        if (seq === state.runSeq) setStatusMessage(msg, false);
      });
      if (seq !== state.runSeq) return;      // a newer run started meanwhile
      render(result);
      document.body.dataset.runState = "done";
    } catch (err) {
      if (seq !== state.runSeq) return;
      setStatusMessage(String(err.message || err), true);
      document.body.dataset.runState = "failed";
    } finally {
      if (seq === state.runSeq) $("run-btn").disabled = false;
    }
  }

  function render(result) {
    state.result = result;
    renderPipeline(result);
    renderTokens(result);
    renderTree(result);
    renderSymbols(result);
    renderErrors(result);
    renderTac(result);
    renderTerminal(result);
    renderStatus(result);
    markGutterLines();
  }

  function setStatusMessage(text, bad) {
    const msg = $("status-msg");
    msg.textContent = text;
    msg.classList.toggle("bad", bad);
  }

  // ------------------------------------------------------------------ pipeline strip and status

  function stageText(name, stage, result) {
    if (stage.status === "skipped") return "skipped: " + stage.reason;
    if (stage.status === "errors") {
      const n = result.errors.filter((e) => e.kind === STAGE_KIND[name]).length;
      return n + (n === 1 ? " error" : " errors");
    }
    return "ran";
  }

  function renderPipeline(result) {
    for (const name of STAGES) {
      const box = document.querySelector('.stage[data-stage="' + name + '"]');
      const stage = result.stages[name];
      box.classList.remove("ran", "errors", "skipped");
      box.classList.add(stage.status);
      const text = stageText(name, stage, result);
      box.querySelector(".stage-status").textContent = text;
      box.title = text;
    }
  }

  function renderStatus(result) {
    const badge = $("status-exit");
    badge.textContent = "exit " + result.exit_code;
    badge.classList.toggle("ok", result.exit_code === 0);
    badge.classList.toggle("bad", result.exit_code !== 0);
    $("status-time").textContent = "compiled in " + result.elapsed_ms + " ms";
    const stderr = $("status-stderr");
    stderr.textContent = result.stderr ? "stderr: " + result.stderr.trim() : "";
    stderr.hidden = !result.stderr;
    setStatusMessage(result.errors.length + (result.errors.length === 1 ? " error" : " errors"),
      false);
  }

  // ------------------------------------------------------------------ tokens

  function renderTokens(result) {
    const body = $("token-body");
    const frag = document.createDocumentFragment();
    result.tokens.forEach((t, i) => {
      const row = el("tr", t.type === "INVALID" ? "invalid" : "");
      row.dataset.type = t.type;
      row.dataset.line = String(t.line);
      row.dataset.col = String(t.col);
      row.append(el("td", "num", String(i + 1)), el("td", "", t.type), el("td", "lexeme", t.lexeme),
        el("td", "num", String(t.line)), el("td", "num", String(t.col)));
      frag.appendChild(row);
    });
    body.replaceChildren(frag);
    fillTokenFilter(result.tokens);
    const invalid = result.tokens.filter((t) => t.type === "INVALID").length;
    const count = $("count-tokens");
    count.textContent = "(" + result.tokens.length + ")";
    count.classList.toggle("bad", invalid > 0);
    applyTokenFilter();
  }

  function fillTokenFilter(tokens) {
    const select = $("token-filter");
    const previous = select.value;
    const types = Array.from(new Set(tokens.map((t) => t.type))).sort();
    select.replaceChildren(new Option("All types", ""));
    for (const type of types) select.appendChild(new Option(type, type));
    select.value = types.indexOf(previous) >= 0 ? previous : "";
  }

  function applyTokenFilter() {
    const wanted = $("token-filter").value;
    let shown = 0;
    let invalid = 0;
    for (const row of $("token-body").children) {
      row.hidden = wanted !== "" && row.dataset.type !== wanted;
      if (!row.hidden) shown++;
      if (row.dataset.type === "INVALID") invalid++;
    }
    $("token-summary").textContent = shown + " shown" + (invalid ? ", " + invalid + " INVALID" : "");
  }

  // ------------------------------------------------------------------ parse tree

  function renderTree(result) {
    $("tree-text").textContent = result.tree_text;
    if (state.svgUrl) URL.revokeObjectURL(state.svgUrl);
    state.svgUrl = null;
    const img = $("tree-img");
    const toggle = $("tree-text-toggle");
    const note = $("tree-note");
    note.textContent = result.tree_note || "";
    note.hidden = !result.tree_note;
    if (result.tree_svg) {
      state.svgUrl = URL.createObjectURL(new Blob([result.tree_svg], { type: "image/svg+xml" }));
      state.needsFit = true;
      img.src = state.svgUrl;
      toggle.disabled = false;
    } else {
      img.removeAttribute("src");
      toggle.checked = true;
      toggle.disabled = true;
    }
    $("download-svg").disabled = !result.tree_svg;
    showTreeView();
  }

  function showTreeView() {
    const textView = $("tree-text-toggle").checked;
    $("tree-text").hidden = !textView;
    $("tree-viewport").hidden = textView;
    for (const id of ["zoom-in", "zoom-out", "zoom-fit", "zoom-reset"]) $(id).disabled = textView;
    if (!textView && state.needsFit) fitTree();
  }

  function applyTransform() {
    $("tree-img").style.transform = "translate(" + state.panX + "px, " + state.panY + "px) scale(" +
      state.zoom + ")";
    $("zoom-level").textContent = Math.round(state.zoom * 100) + "%";
  }

  /** Scale the whole tree into the visible area (waits until the panel is visible). */
  function fitTree() {
    const img = $("tree-img");
    const view = $("tree-viewport");
    if (!img.naturalWidth || !view.clientWidth) return;   // not loaded or not visible yet
    state.needsFit = false;
    state.zoom = Math.min(view.clientWidth / img.naturalWidth, view.clientHeight / img.naturalHeight, 1) * 0.96;
    state.panX = (view.clientWidth - img.naturalWidth * state.zoom) / 2;
    state.panY = (view.clientHeight - img.naturalHeight * state.zoom) / 2;
    applyTransform();
  }

  /** Zoom by `factor` keeping the point (x, y) of the viewport still. */
  function zoomAt(x, y, factor) {
    const zoom = Math.min(Math.max(state.zoom * factor, 0.05), 8);
    state.panX = x - (x - state.panX) * (zoom / state.zoom);
    state.panY = y - (y - state.panY) * (zoom / state.zoom);
    state.zoom = zoom;
    applyTransform();
  }

  function zoomCentre(factor) {
    const view = $("tree-viewport");
    zoomAt(view.clientWidth / 2, view.clientHeight / 2, factor);
  }

  function setupTreeViewer() {
    const view = $("tree-viewport");
    let drag = null;
    view.addEventListener("wheel", (e) => {
      e.preventDefault();
      const rect = view.getBoundingClientRect();
      zoomAt(e.clientX - rect.left, e.clientY - rect.top, Math.exp(-e.deltaY * 0.0015));
    }, { passive: false });
    view.addEventListener("pointerdown", (e) => {
      drag = { x: e.clientX - state.panX, y: e.clientY - state.panY };
      view.setPointerCapture(e.pointerId);
      view.classList.add("panning");
    });
    view.addEventListener("pointermove", (e) => {
      if (!drag) return;
      state.panX = e.clientX - drag.x;
      state.panY = e.clientY - drag.y;
      applyTransform();
    });
    const stop = () => { drag = null; view.classList.remove("panning"); };
    view.addEventListener("pointerup", stop);
    view.addEventListener("pointercancel", stop);
    $("tree-img").addEventListener("load", fitTree);
    $("zoom-in").addEventListener("click", () => zoomCentre(1.25));
    $("zoom-out").addEventListener("click", () => zoomCentre(0.8));
    $("zoom-fit").addEventListener("click", () => { state.needsFit = true; fitTree(); });
    $("zoom-reset").addEventListener("click", () => { state.zoom = 1; state.panX = 10; state.panY = 10; applyTransform(); });
    $("download-svg").addEventListener("click", downloadSvg);
    $("tree-text-toggle").addEventListener("change", showTreeView);
    window.addEventListener("resize", () => { if (state.svgUrl) { state.needsFit = true; fitTree(); } });
  }

  function downloadSvg() {
    if (!state.svgUrl) return;
    const link = el("a");
    link.href = state.svgUrl;
    link.download = "parse_tree.svg";
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  // ------------------------------------------------------------------ symbol tables

  /** Split one table row on runs of 2+ spaces (column values never contain two spaces). */
  function splitRow(line) {
    return line.trim().split(/\s{2,}/);
  }

  /** Parse `SymbolTable.dump()` text into scopes; null if it does not have the expected shape. */
  function parseScopes(text) {
    const scopes = [];
    for (const block of text.split("\n\n")) {
      const lines = block.split("\n");
      if (!/^Scope \d+ \(.*\)$/.test(lines[0]) || lines.length < 2) return null;
      if (lines.length === 2 && lines[1].trim() === "(empty)") {
        scopes.push({ title: lines[0], header: null, rows: [] });
        continue;
      }
      const header = splitRow(lines[1]);
      const rows = lines.slice(2).map(splitRow);
      if (rows.some((r) => r.length !== header.length)) return null;
      scopes.push({ title: lines[0], header: header, rows: rows });
    }
    return scopes;
  }

  function scopeElement(scope) {
    const box = el("div", "scope");
    box.appendChild(el("h3", "", scope.title));
    if (!scope.header) {
      box.appendChild(el("p", "empty-scope", "(empty)"));
      return box;
    }
    const table = el("table", "grid");
    const headRow = el("tr");
    for (const name of scope.header) headRow.appendChild(el("th", /^(LEVEL|LINE)$/.test(name) ? "num" : "", name));
    table.appendChild(el("thead")).appendChild(headRow);
    const body = table.appendChild(el("tbody"));
    for (const row of scope.rows) {
      const tr = el("tr");
      row.forEach((cell, i) => tr.appendChild(el("td", /^(LEVEL|LINE)$/.test(scope.header[i]) ? "num" : "", cell)));
      body.appendChild(tr);
    }
    box.appendChild(table);
    return box;
  }

  function renderSymbols(result) {
    const out = $("symbols-out");
    const text = result.symbols_text;
    const scopes = text && !text.startsWith("(") ? parseScopes(text) : null;
    if (scopes) {
      out.replaceChildren(...scopes.map(scopeElement));
    } else {
      out.replaceChildren(el("pre", "mono", text || "(nothing to show)"));   // fallback: the CLI text
    }
  }

  // ------------------------------------------------------------------ errors

  function renderErrors(result) {
    const list = $("error-list");
    const items = result.errors.map((e) => {
      const item = el("li", e.kind.toLowerCase());
      item.append(el("span", "kind", e.kind), document.createTextNode(e.text));
      item.title = "Click to show line " + e.line + " in the editor";
      item.addEventListener("click", () => highlightLine(e.line, e.col));
      return item;
    });
    if (result.stderr) items.push(el("li", "syntax", "stderr: " + result.stderr.trim()));
    if (items.length === 0) items.push(el("li", "none", "(none) No errors."));
    list.replaceChildren(...items);
    const count = $("count-errors");
    count.textContent = "(" + result.errors.length + ")";
    count.classList.toggle("bad", result.errors.length > 0);
  }

  // ------------------------------------------------------------------ TAC and terminal

  /** One TAC line with label definitions, label uses and func headers highlighted. */
  function tacLine(line) {
    if (/^L\d+:$/.test(line)) return el("span", "tac-label", line);
    if (/^(func \S+:|endfunc|globals:)$/.test(line)) return el("span", "tac-func", line);
    const span = el("span");
    for (const part of line.split(/(\bL\d+\b)/)) {
      span.appendChild(/^L\d+$/.test(part) ? el("span", "tac-label", part) : document.createTextNode(part));
    }
    return span;
  }

  function renderTac(result) {
    const out = $("tac-out");
    const stage = result.stages.tac;
    if (stage.status === "skipped") {
      out.replaceChildren(document.createTextNode("(skipped: " + stage.reason + ")"));
      $("tac-summary").textContent = "";
      $("copy-tac").disabled = true;
      return;
    }
    const frag = document.createDocumentFragment();
    for (const line of result.tac) frag.append(tacLine(line), "\n");
    if (result.tac.length === 0) frag.append("(none)");
    out.replaceChildren(frag);
    $("tac-summary").textContent = result.tac.length + " lines";
    $("copy-tac").disabled = result.tac.length === 0;
  }

  async function copyTac() {
    const text = state.result.tac.join("\n") + "\n";
    try {
      await navigator.clipboard.writeText(text);
      setStatusMessage("TAC copied to the clipboard", false);
    } catch (err) {
      setStatusMessage("Copy failed: select the text and copy it by hand", true);
    }
  }

  function renderTerminal(result) {
    $("terminal-out").textContent = result.terminal;
    const stderr = $("stderr-out");
    stderr.textContent = result.stderr ? "stderr:\n" + result.stderr : "";
    stderr.hidden = !result.stderr;
  }

  // ------------------------------------------------------------------ tabs and start-up

  function setTab(name) {
    for (const tab of document.querySelectorAll(".tab")) {
      tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
    }
    for (const panel of document.querySelectorAll(".panel")) {
      panel.hidden = panel.id !== "panel-" + name;
    }
    if (name === "tree" && state.needsFit) fitTree();
  }

  function setupDragAndDrop() {
    const editor = $("editor");
    const show = (on) => { editor.classList.toggle("dragging", on); $("drop-hint").hidden = !on; };
    editor.addEventListener("dragover", (e) => { e.preventDefault(); show(true); });
    editor.addEventListener("dragleave", () => show(false));
    editor.addEventListener("drop", (e) => {
      e.preventDefault();
      show(false);
      if (e.dataTransfer.files.length) readFile(e.dataTransfer.files[0]);
    });
  }

  function setupEvents() {
    const source = $("source");
    source.addEventListener("input", onEditorInput);
    source.addEventListener("scroll", syncScroll);
    $("run-btn").addEventListener("click", run);
    $("upload-btn").addEventListener("click", () => $("file-input").click());
    $("file-input").addEventListener("change", (e) => {
      if (e.target.files.length) readFile(e.target.files[0]);
      e.target.value = "";
    });
    $("samples").addEventListener("change", (e) => { if (e.target.value) loadSample(e.target.value); });
    $("token-filter").addEventListener("change", applyTokenFilter);
    $("token-body").addEventListener("click", (e) => {
      const row = e.target.closest("tr");
      if (row) highlightLine(Number(row.dataset.line), Number(row.dataset.col));
    });
    $("copy-tac").addEventListener("click", copyTac);
    for (const tab of document.querySelectorAll(".tab")) {
      tab.addEventListener("click", () => setTab(tab.dataset.tab));
    }
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); run(); }
    });
  }

  /** `?sample=NAME&tab=NAME` loads and runs a sample on start (used for screenshots). */
  async function start() {
    setupEvents();
    setupTreeViewer();
    setupDragAndDrop();
    updateGutter();
    const params = new URLSearchParams(location.search);
    if (params.get("tab")) setTab(params.get("tab"));
    if (backend.warmup) {
      backend.warmup((msg, bad) => {
        if (state.runSeq === 0) setStatusMessage(msg, Boolean(bad));
      });
    }
    try {
      await loadSamples();
      const initialSample = params.get("sample") || backend.defaultSample || "";
      if (initialSample) await loadSample(initialSample);
    } catch (err) {
      setStatusMessage(String(err.message || err), true);
      document.body.dataset.runState = "failed";
    }
  }

  start();
})();
