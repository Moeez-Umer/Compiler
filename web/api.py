"""Compile one source text for the web page (Phase 10, D-055).

The pipeline policy and every text section come from `src/main.py` itself (`run_pipeline`,
`build_sections` and the `build_*_section` helpers), so the page cannot drift from the CLI.
Only two small rules that live inline in `main.py` are mirrored here, and the parity test in
`tests/test_web.py` compares them with the real CLI: the exit-code rule of `run()` and the
leading-BOM rule of `read_source()` (D-045). Nothing is printed and nothing is written to disk.
"""
import shutil
import time

from src.main import (EXIT_COMPILE_ERROR, EXIT_OK, Compiled, build_sections,
                      build_symbols_section, build_tac_section, build_tree_section,
                      run_pipeline)
from src.tree_export import tree_to_dot

BOM = "\ufeff"
# Same text as the RecursionError safety net in `src/main.py:run` (stderr, exit 1).
RECURSION_MESSAGE = "error: program is nested too deeply to process (recursion limit exceeded)"
# Graphviz gets slow and the picture unreadable on very large trees; the text view still works.
MAX_SVG_NODES = 1500
STAGE_KINDS = {"lexer": "Lexical", "parser": "Syntax", "semantic": "Semantic"}


def compile_source(source: str, with_svg: bool = True) -> dict:
    """Run the CLI pipeline on `source` and return every view the page shows.

    `with_svg=False` skips Graphviz (the parity tests do not need the picture).
    """
    started = time.perf_counter()
    if source.startswith(BOM):
        # `read_source` opens files as utf-8-sig, which drops exactly one leading BOM (D-045).
        source = source[1:]
    try:
        compiled = run_pipeline(source)
        sections, tree_ok = build_sections(compiled, set())
        result = build_result(compiled, sections, tree_ok, with_svg)
    except RecursionError:
        result = recursion_result()
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


def build_result(compiled: Compiled, sections: list[str], tree_ok: bool, with_svg: bool) -> dict:
    """Assemble the JSON-ready dict for a pipeline run that finished normally."""
    has_errors = compiled.errors.has_errors()
    tree_text = section_body(build_tree_section(compiled)[0])
    svg, note = tree_svg(compiled, tree_ok) if with_svg else (None, "SVG not requested")
    return {
        "exit_code": EXIT_COMPILE_ERROR if has_errors or not tree_ok else EXIT_OK,
        "stages": stage_statuses(compiled),
        "tokens": [{"type": t.type.name, "lexeme": t.lexeme, "line": t.line, "col": t.col}
                   for t in compiled.tokens],
        "errors": [{"kind": e.kind, "line": e.line, "col": e.col, "message": e.message,
                    "text": e.format()} for e in compiled.errors.all()],
        "tree_text": tree_text,
        "tree_svg": svg,
        "tree_note": note,
        "symbols_text": section_body(build_symbols_section(compiled)),
        "tac": compiled.tac if compiled.tac is not None else [],
        # `print` in `run()` adds one newline after the joined sections.
        "terminal": "\n\n".join(sections) + "\n",
        "stderr": "",
    }


def recursion_result() -> dict:
    """The CLI's safety net: nothing on stdout, one line on stderr, exit 1 (D-042)."""
    reason = "program is nested too deeply to process"
    return {
        "exit_code": EXIT_COMPILE_ERROR,
        "stages": {name: {"status": "skipped", "reason": reason}
                   for name in ("lexer", "parser", "semantic", "tac")},
        "tokens": [], "errors": [], "tree_text": "", "tree_svg": None, "tree_note": reason,
        "symbols_text": "", "tac": [], "terminal": "", "stderr": RECURSION_MESSAGE + "\n",
    }


def section_body(section: str) -> str:
    """Drop the `== NAME ==` header line of a section built by `src/main.py`."""
    return section.split("\n", 1)[1] if "\n" in section else ""


def skip_reason(section: str) -> str | None:
    """The `<reason>` of a `(skipped: <reason>)` section body, or None if the stage ran."""
    body = section_body(section)
    if body.startswith("(skipped: ") and body.endswith(")"):
        return body[len("(skipped: "):-1]
    return None


def stage_statuses(compiled: Compiled) -> dict:
    """Status of the four stages: "ran", "errors" (its own kind was reported) or "skipped".

    Skip reasons are taken from the CLI's own skip lines, so the wording cannot differ.
    """
    stages = {}
    for name, kind in STAGE_KINDS.items():
        status = "errors" if compiled.errors.has_kind(kind) else "ran"
        stages[name] = {"status": status, "reason": None}
    symbols_skip = skip_reason(build_symbols_section(compiled))
    if symbols_skip is not None:
        stages["semantic"] = {"status": "skipped", "reason": symbols_skip}
    tac_skip = skip_reason(build_tac_section(compiled))
    stages["tac"] = ({"status": "skipped", "reason": tac_skip} if tac_skip is not None
                     else {"status": "ran", "reason": None})
    return stages


def count_nodes(root) -> int:
    """Count tree nodes with an explicit stack (a deep tree must not hit the recursion limit)."""
    count = 0
    stack = [root]
    while stack:
        node = stack.pop()
        count += 1
        stack.extend(node.children())
    return count


def tree_svg(compiled: Compiled, tree_ok: bool) -> tuple[str | None, str | None]:
    """Draw the tree as SVG text with Graphviz; return (svg, None) or (None, reason)."""
    if not tree_ok:
        return None, "Tree is nested too deeply to draw; nothing to show."
    nodes = count_nodes(compiled.tree)
    if nodes > MAX_SVG_NODES:
        return None, (f"Tree has {nodes} nodes, more than the {MAX_SVG_NODES} drawn as SVG; "
                      "use the Text view.")
    if shutil.which("dot") is None:
        return None, "Graphviz 'dot' program not found (macOS: brew install graphviz)."
    try:
        import graphviz   # imported here so the page still works without the package
        dot = tree_to_dot(compiled.tree)
        svg = graphviz.Source(dot).pipe(format="svg").decode("utf-8")
    except RecursionError:
        return None, "Tree is nested too deeply to draw; use the Text view."
    except Exception as exc:   # any Graphviz problem only costs the picture, never the page
        return None, f"Graphviz could not draw the tree ({type(exc).__name__})."
    # Keep only the <svg> element: no XML prolog or DOCTYPE is needed inside an <img>.
    return svg[svg.find("<svg"):], None
