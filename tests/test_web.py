"""Phase 10 tests: the local web front-end (D-050 to D-055).

The server runs in a thread on a free port. The parity tests send every program to
POST /api/compile and compare the reply with `python src/main.py FILE` run as a subprocess
(stdout, stderr and exit code, compared as text decoded from the raw bytes).
"""
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import src.main
from web import api
from web import server as web_server
from web.api import compile_source
from web.server import MAX_BODY, THREAD_STACK_BYTES, make_server

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "src" / "main.py"
STATIC = ROOT / "web" / "static"
PARITY_FILES = (sorted((ROOT / "samples").glob("*.sl"))
                + sorted((ROOT / "tests" / "valid").glob("*.sl"))
                + sorted((ROOT / "tests" / "invalid").glob("*.sl"))
                + sorted((ROOT / "tests" / "golden").glob("*.sl")))
SMALL_PROGRAM = "int main() {\n    int x = 1;\n    return x;\n}\n"
DEEP_CHAIN = "int main() {\n    return " + "1 + " * 3000 + "1;\n}\n"
DEEP_BRACES = "int main() " + "{" * 600 + "return 1;" + "}" * 600 + "\n"

needs_dot = pytest.mark.skipif(shutil.which("dot") is None, reason="graphviz `dot` not installed")


# ------------------------------------------------------------------ helpers

@pytest.fixture(scope="module")
def server():
    """One quiet server on 127.0.0.1 and a free port for the whole module."""
    srv = make_server(0, quiet=True)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def request(srv, method, path, body=None, headers=None):
    """Send one request; return (status, response headers, body bytes)."""
    host, port = srv.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.headers, response.read()
    finally:
        conn.close()


def post_compile(srv, source, svg=False):
    """POST /api/compile and return the decoded JSON reply (asserting status 200)."""
    body = json.dumps({"source": source, "svg": svg}).encode("utf-8")
    status, _, data = request(srv, "POST", "/api/compile", body,
                              {"Content-Type": "application/json"})
    assert status == 200, data
    return json.loads(data)


def cli(path):
    """Run `python src/main.py PATH` (no flags); return (exit code, stdout, stderr)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, str(MAIN), str(path)], cwd=ROOT, env=env,
                          capture_output=True, timeout=9)
    return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")


def errors_section(stdout):
    """The lines of the CLI's `== ERRORS ==` section ([] for `(none)`)."""
    body = stdout.split("== ERRORS ==\n", 1)[1].split("\n\n== ", 1)[0].rstrip("\n")
    return [] if body == "(none)" else body.split("\n")


def assert_same_as_cli(reply, path):
    """Exit code, stdout, stderr and the error list must equal the real CLI run."""
    code, out, err = cli(path)
    assert reply["terminal"] == out
    assert reply["stderr"] == err
    assert reply["exit_code"] == code
    if out:
        assert [e["text"] for e in reply["errors"]] == errors_section(out)
    for e in reply["errors"]:
        assert e["text"] == f"[{e['kind']} Error] Line {e['line']}, Col {e['col']}: {e['message']}"


def compare_text_with_cli(srv, tmp_path, data: bytes):
    """Write `data` to a file for the CLI, post the same text to the server, compare."""
    path = tmp_path / "prog.sl"
    path.write_bytes(data)
    reply = post_compile(srv, data.decode("utf-8"))
    assert_same_as_cli(reply, path)
    return reply


# ------------------------------------------------------------------ parity with the CLI

def test_parity_file_list_is_complete():
    """5 samples + 11 valid + 84 invalid + 9 golden programs (a glob mistake would hide files)."""
    assert len(PARITY_FILES) == 109


@pytest.mark.parametrize("path", PARITY_FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_web_output_equals_cli(server, path):
    """The page's errors, terminal text and exit code equal `python src/main.py FILE`."""
    reply = post_compile(server, path.read_bytes().decode("utf-8"))
    assert_same_as_cli(reply, path)


def test_parity_utf8_bom(server, tmp_path):
    """A leading BOM is dropped exactly like the CLI's utf-8-sig read (D-045)."""
    reply = compare_text_with_cli(server, tmp_path, b"\xef\xbb\xbf" + SMALL_PROGRAM.encode())
    assert reply["exit_code"] == 0
    assert (reply["tokens"][0]["line"], reply["tokens"][0]["col"]) == (1, 1)


def test_parity_crlf(server, tmp_path):
    """CRLF line endings: same output and same line numbers as the CLI."""
    source = "int main() {\r\n    int x = 2.5;\r\n    return x;\r\n}\r\n"
    reply = compare_text_with_cli(server, tmp_path, source.encode())
    assert [e["line"] for e in reply["errors"]] == [2]


def test_parity_3000_term_chain(server, tmp_path):
    """Tree too deep to print: same exit code, stdout and stderr as the CLI (thread stack, D-052)."""
    reply = compare_text_with_cli(server, tmp_path, DEEP_CHAIN.encode())
    assert reply["exit_code"] == 1
    assert reply["tree_text"] == "(skipped: nested too deeply to print)"


def test_parity_deep_brace_nesting(server, tmp_path):
    """600 nested blocks: same exit code, stderr, stages and error messages as the CLI.

    The exact column of `Program is nested too deeply` depends on how many Python frames sit
    above `parse()`: the HTTP worker thread adds ~9 frames compared to `src/main.py`, so it
    hits Python's 1000-frame limit ~3 blocks earlier (Col 339 vs Col 342; logged in D-052).
    """
    path = tmp_path / "prog.sl"
    path.write_bytes(DEEP_BRACES.encode())
    reply = post_compile(server, DEEP_BRACES)
    code, out, err = cli(path)
    assert reply["exit_code"] == code == 1
    assert reply["stderr"] == err == ""
    web_errs = [e["text"] for e in reply["errors"]]
    cli_errs = errors_section(out)
    assert len(web_errs) == len(cli_errs)
    assert any("Program is nested too deeply" in msg for msg in web_errs)
    assert any("Program is nested too deeply" in msg for msg in cli_errs)
    # Normalising only the RecursionError column makes the entire terminal output match the CLI.
    cli_col = next(int(m.split("Col ")[1].split(":")[0]) for m in cli_errs if "too deeply" in m)
    web_col = next(e["col"] for e in reply["errors"] if "too deeply" in e["message"])
    assert abs(cli_col - web_col) <= 15
    normalized = reply["terminal"].replace(
        f"Col {web_col}: Program is nested too deeply",
        f"Col {cli_col}: Program is nested too deeply",
    )
    assert normalized == out


def test_parity_empty_source(server, tmp_path):
    """An empty program works and equals the CLI on an empty file."""
    reply = compare_text_with_cli(server, tmp_path, b"")
    assert reply["exit_code"] == 0 and reply["tokens"][0]["type"] == "EOF"


def test_recursion_safety_net_matches_cli(monkeypatch, tmp_path, capsys):
    """If the pipeline raises RecursionError, the page reports what `run()` prints."""
    def explode(source):
        raise RecursionError

    path = tmp_path / "prog.sl"
    path.write_text(SMALL_PROGRAM)
    monkeypatch.setattr(src.main, "run_pipeline", explode)
    monkeypatch.setattr(api, "run_pipeline", explode)
    code = src.main.run(str(path), set())
    captured = capsys.readouterr()
    reply = compile_source(SMALL_PROGRAM)
    assert (reply["exit_code"], reply["terminal"], reply["stderr"]) == (code, captured.out,
                                                                        captured.err)


def test_stage_statuses_follow_the_pipeline_policy(server):
    """Lexical/syntax errors skip semantic and TAC; semantic errors skip TAC only."""
    syntax = post_compile(server, (ROOT / "samples" / "errors_lexical_syntax.sl").read_text())
    semantic = post_compile(server, (ROOT / "samples" / "errors_semantic.sl").read_text())
    clean = post_compile(server, SMALL_PROGRAM)
    assert syntax["stages"]["semantic"] == {"status": "skipped", "reason": "lexical or syntax errors"}
    assert syntax["stages"]["tac"] == {"status": "skipped", "reason": "compilation errors"}
    assert semantic["stages"]["semantic"]["status"] == "errors"
    assert semantic["stages"]["tac"]["status"] == "skipped"
    assert {s["status"] for s in clean["stages"].values()} == {"ran"}
    assert clean["tac"] == ["func main:", "  x = 1", "  return x", "endfunc"]


# ------------------------------------------------------------------ SVG

@needs_dot
def test_svg_for_valid_sample(server):
    """With svg on, a valid program gets an SVG that starts with <svg and no note."""
    reply = post_compile(server, (ROOT / "samples" / "valid_program.sl").read_text(), svg=True)
    assert reply["tree_svg"].startswith("<svg")
    assert reply["tree_svg"].rstrip().endswith("</svg>")
    assert reply["tree_note"] is None


def test_svg_node_limit(monkeypatch):
    """A tree larger than MAX_SVG_NODES is not drawn; the note says why."""
    monkeypatch.setattr(api, "MAX_SVG_NODES", 5)
    reply = compile_source(SMALL_PROGRAM, with_svg=True)
    assert reply["tree_svg"] is None
    assert "nodes, more than the 5 drawn as SVG" in reply["tree_note"]


def test_svg_without_dot(monkeypatch):
    """No `dot` program: the page still works, the note gives the install hint."""
    monkeypatch.setattr(api.shutil, "which", lambda name: None)
    reply = compile_source(SMALL_PROGRAM, with_svg=True)
    assert reply["tree_svg"] is None and "'dot' program not found" in reply["tree_note"]
    assert reply["exit_code"] == 0


def test_svg_skipped_when_not_requested():
    """with_svg=False never calls Graphviz."""
    reply = compile_source(SMALL_PROGRAM, with_svg=False)
    assert reply["tree_svg"] is None and reply["tree_note"] == "SVG not requested"


# ------------------------------------------------------------------ request checks

def test_oversized_body_gives_413(server):
    """A body over 256 KB is refused with 413 (real body and header-only)."""
    body = b"x" * (MAX_BODY + 1)
    status, _, data = request(server, "POST", "/api/compile", body)
    assert status == 413 and "error" in json.loads(data)
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.putrequest("POST", "/api/compile")
    conn.putheader("Content-Length", str(50 * 1024 * 1024))
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()


def test_body_of_exactly_256_kb_is_accepted(server):
    """The limit is inclusive: a 256 KB JSON body (one comment) compiles."""
    prefix, suffix = b'{"source": "//', b'", "svg": false}'
    body = prefix + b"a" * (MAX_BODY - len(prefix) - len(suffix)) + suffix
    assert len(body) == MAX_BODY
    status, _, data = request(server, "POST", "/api/compile", body)
    assert status == 200 and json.loads(data)["exit_code"] == 0


@pytest.mark.parametrize("body", [b"{not json", b"[1, 2]", b'{"source": 42}', b"{}",
                                  b'{"source": null}', b'{"source": "x", "svg": "yes"}',
                                  b"\xff\xfe"])
def test_bad_request_gives_400(server, body):
    """Bad JSON, a non-object, a non-string source or a bad svg flag is 400."""
    status, _, data = request(server, "POST", "/api/compile", body)
    assert status == 400 and "error" in json.loads(data)


def test_missing_content_length_gives_400(server):
    """Without Content-Length the body size cannot be checked, so it is refused."""
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.putrequest("POST", "/api/compile")
    conn.endheaders()
    assert conn.getresponse().status == 400
    conn.close()


def test_unexpected_exception_gives_500_without_traceback(server, monkeypatch):
    """Any crash inside a route is a 500 JSON message; the server keeps serving."""
    def broken(source, with_svg=True):
        raise ValueError("secret internal detail")

    monkeypatch.setattr(web_server, "compile_source", broken)
    status, _, data = request(server, "POST", "/api/compile", b'{"source": ""}')
    assert status == 500
    assert json.loads(data) == {"error": "internal server error"}
    assert b"Traceback" not in data and b"secret" not in data
    monkeypatch.undo()
    assert post_compile(server, "")["exit_code"] == 0


# ------------------------------------------------------------------ routes and whitelist

@pytest.mark.parametrize("path", [
    "/static/../server.py", "/static/%2e%2e/server.py", "/static/..%2fserver.py",
    "/static/../../README.md", "/static/", "/static/missing.js", "/static/%2fetc%2fpasswd",
    "/api/samples/../README.md", "/api/samples/%2e%2e%2fREADME.md", "/api/samples/..",
    "/api/samples/valid_program_tree.png", "/api/samples/missing.sl", "/nope",
])
def test_path_traversal_and_unknown_files_give_404(server, path):
    """Only files listed in web/static and samples/*.sl are served."""
    status, _, data = request(server, "GET", path)
    assert status == 404 and json.loads(data) == {"error": "not found"}


def test_server_is_bound_to_localhost_only(server):
    """The listening socket is 127.0.0.1, never 0.0.0.0."""
    assert server.server_address[0] == "127.0.0.1"
    assert server.socket.getsockname()[0] == "127.0.0.1"


def test_make_server_sets_the_thread_stack_size(server):
    """make_server itself sets the larger worker-thread stack (D-052)."""
    assert threading.stack_size() == THREAD_STACK_BYTES


def test_index_and_static_files(server):
    """GET / is the page; static files have the right type and the CSP header."""
    status, headers, data = request(server, "GET", "/")
    assert status == 200 and b"<title>SmartLang compiler</title>" in data
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    for name, kind in [("app.js", "text/javascript"), ("style.css", "text/css")]:
        status, headers, data = request(server, "GET", f"/static/{name}")
        assert status == 200 and headers["Content-Type"].startswith(kind)
        assert data == (STATIC / name).read_bytes()


def test_samples_list_and_whitelisted_sample(server):
    """The sample list is exactly samples/*.sl; one sample comes back unchanged."""
    status, _, data = request(server, "GET", "/api/samples")
    assert status == 200
    assert json.loads(data)["samples"] == sorted(p.name for p in (ROOT / "samples").glob("*.sl"))
    status, _, data = request(server, "GET", "/api/samples/valid_program.sl")
    reply = json.loads(data)
    assert reply["source"] == (ROOT / "samples" / "valid_program.sl").read_bytes().decode()


def test_static_files_follow_the_csp_rules():
    """No innerHTML and no inline style attributes anywhere in the page code (D-054)."""
    for path in STATIC.iterdir():
        text = path.read_text()
        assert "innerHTML" not in text and "outerHTML" not in text, path.name
        assert "style=" not in text and "setAttribute('style'" not in text, path.name
        assert 'setAttribute("style"' not in text and "<style" not in text, path.name
        assert "<script>" not in text and " on" + "click=" not in text, path.name


def test_requests_write_nothing_to_disk(server):
    """Compiling and serving files leaves the repository untouched."""
    def snapshot():
        skip = {".git", ".venv", "__pycache__", ".pytest_cache"}
        files = {}
        for folder, dirs, names in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in names:
                path = os.path.join(folder, name)
                files[path] = os.stat(path).st_mtime_ns
        return files

    before = snapshot()
    post_compile(server, (ROOT / "samples" / "valid_program.sl").read_text(), svg=True)
    request(server, "GET", "/")
    request(server, "GET", "/api/samples/errors_semantic.sl")
    assert snapshot() == before
