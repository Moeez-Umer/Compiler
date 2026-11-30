"""Build the static GitHub Pages bundle for the SmartLang web front-end.

Assembles `index.html`, `style.css`, `app.js`, the Pyodide/Graphviz WASM worker, and
`bundle.json` (containing `src/*.py`, `web/api.py`, and `samples/*.sl`) into an output
directory ready for GitHub Pages (default `_site/`). Standard library only.

Usage: python web/build_pages.py [--out _site]
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "web" / "static"
PAGES_DIR = ROOT / "web" / "pages"
SAMPLES_DIR = ROOT / "samples"
SRC_DIR = ROOT / "src"

PYTHON_FILES = (
    "web/__init__.py",
    "web/api.py",
)


def read_utf8(path: Path) -> str:
    """Read a UTF-8 text file keeping exact newline sequences."""
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def collect_python_sources() -> dict[str, str]:
    """Return `{relative_posix_path: source}` for `src/*.py` and `web/api.py`."""
    sources: dict[str, str] = {}
    for path in sorted(SRC_DIR.glob("*.py")):
        sources[path.relative_to(ROOT).as_posix()] = read_utf8(path)
    for rel in PYTHON_FILES:
        sources[rel] = read_utf8(ROOT / rel)
    return sources


def collect_samples() -> dict[str, str]:
    """Return `{name: source}` for every `.sl` file in `samples/`."""
    return {
        path.name: read_utf8(path)
        for path in sorted(SAMPLES_DIR.glob("*.sl"))
        if path.is_file()
    }


def transform_index_html(html: str) -> str:
    """Adapt `web/static/index.html` for static relative hosting on GitHub Pages."""
    out = html.replace(
        '<link rel="stylesheet" href="/static/style.css">',
        '<meta name="referrer" content="no-referrer">\n'
        '<link rel="stylesheet" href="./style.css">',
        1,
    )
    out = out.replace(
        '<script src="/static/app.js" defer></script>',
        '<script src="./pages-backend.js" defer></script>\n'
        '<script src="./app.js" defer></script>',
        1,
    )
    if "./pages-backend.js" not in out or "./style.css" not in out:
        raise RuntimeError("index.html template did not match expected asset tags")
    return out


def build_site(out_dir: Path) -> None:
    """Build the complete static site into `out_dir`."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    index_html = transform_index_html(read_utf8(STATIC_DIR / "index.html"))
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")

    for src in (
        STATIC_DIR / "style.css",
        STATIC_DIR / "app.js",
        PAGES_DIR / "pages-backend.js",
        PAGES_DIR / "compiler-worker.js",
    ):
        shutil.copyfile(src, out_dir / src.name)

    bundle = {
        "python": collect_python_sources(),
        "samples": collect_samples(),
    }
    bundle_json = json.dumps(bundle, ensure_ascii=False)
    (out_dir / "bundle.json").write_text(bundle_json, encoding="utf-8")


def main(argv: list[str]) -> int:
    """CLI entrypoint for building the static site."""
    parser = argparse.ArgumentParser(description="Build SmartLang static site for GitHub Pages")
    parser.add_argument("--out", default="_site", help="output directory (default: _site)")
    args = parser.parse_args(argv)
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    build_site(out_dir)
    files = sorted(p.name for p in out_dir.iterdir())
    total_kb = sum(p.stat().st_size for p in out_dir.iterdir() if p.is_file()) / 1024
    print(f"Built GitHub Pages site in {out_dir} ({len(files)} files, {total_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
