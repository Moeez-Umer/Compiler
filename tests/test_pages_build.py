"""Tests for the static GitHub Pages build (`web/build_pages.py` and `web/pages/`)."""
import json
from pathlib import Path

from web.build_pages import build_site

ROOT = Path(__file__).resolve().parent.parent
PAGES_DIR = ROOT / "web" / "pages"


def test_build_site_bundles_all_sources_and_samples(tmp_path):
    """Static build outputs all assets, `.nojekyll`, and every Python/sample file."""
    out = tmp_path / "_site"
    build_site(out)

    expected_files = {
        ".nojekyll",
        "index.html",
        "style.css",
        "app.js",
        "pages-backend.js",
        "compiler-worker.js",
        "bundle.json",
    }
    assert {p.name for p in out.iterdir()} == expected_files

    html = (out / "index.html").read_text(encoding="utf-8")
    assert 'href="./style.css"' in html
    assert 'src="./pages-backend.js"' in html
    assert 'src="./app.js"' in html
    assert "/static/" not in html

    bundle = json.loads((out / "bundle.json").read_text(encoding="utf-8"))
    expected_src = {p.relative_to(ROOT).as_posix() for p in (ROOT / "src").glob("*.py")}
    assert expected_src.issubset(bundle["python"].keys())
    assert "web/__init__.py" in bundle["python"]
    assert "web/api.py" in bundle["python"]

    expected_samples = {p.name for p in (ROOT / "samples").glob("*.sl")}
    assert set(bundle["samples"].keys()) == expected_samples
    for name in expected_samples:
        raw = (ROOT / "samples" / name).read_bytes().decode("utf-8")
        assert bundle["samples"][name] == raw


def test_pages_js_avoids_dangerous_dom_sinks():
    """Pages scripts follow the same no-innerHTML / no-inline-style hygiene as web/static."""
    for path in PAGES_DIR.iterdir():
        text = path.read_text(encoding="utf-8")
        assert "innerHTML" not in text and "outerHTML" not in text, path.name
        assert "style=" not in text and "setAttribute('style'" not in text, path.name
        assert 'setAttribute("style"' not in text and "<style" not in text, path.name
