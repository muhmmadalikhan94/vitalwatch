"""Render docs/report.md to docs/VitalWatch_Report.pdf.

Markdown -> HTML (python-markdown) -> PDF (headless Chrome / Edge / Chromium).

    pip install markdown
    python scripts/build_report_pdf.py [--browser PATH]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "google-chrome",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
]

CSS = """
@page { size: A4; margin: 18mm 16mm 18mm 16mm; }
body { font-family: 'Segoe UI', 'Helvetica Neue', Arial, sans-serif; font-size: 10.3pt; line-height: 1.5; color: #1c2430; }
h1 { font-size: 22pt; margin: 0 0 4pt; color: #0d2b45; }
h2 { font-size: 14.5pt; margin: 20pt 0 6pt; color: #0d2b45; border-bottom: 1.5px solid #d5dde6; padding-bottom: 3pt; page-break-after: avoid; }
h3 { font-size: 11.5pt; margin: 14pt 0 4pt; color: #17486f; page-break-after: avoid; }
p, li { text-align: justify; }
code { font-family: Consolas, 'Cascadia Mono', Menlo, monospace; font-size: 8.8pt; background: #f1f4f7; padding: 0 3px; border-radius: 3px; }
pre { background: #f1f4f7; padding: 8pt 10pt; border-radius: 6px; font-size: 8.6pt; overflow: hidden; page-break-inside: avoid; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0 10pt; font-size: 8.8pt; page-break-inside: avoid; }
th, td { border: 1px solid #d5dde6; padding: 3.5pt 6pt; vertical-align: top; }
th { background: #eef3f8; text-align: left; }
td { text-align: left; }
img { max-width: 100%; display: block; margin: 8pt auto; page-break-inside: avoid; }
em { color: #3b4b5c; }
blockquote { border-left: 3px solid #9fb6cc; margin: 8pt 0; padding: 2pt 10pt; color: #3b4b5c; background: #f7f9fb; }
.title { border-bottom: 3px solid #0d2b45; padding-bottom: 8pt; margin-bottom: 12pt; }
.title p { margin: 2pt 0; color: #4a5a6a; text-align: left; }
hr { border: 0; border-top: 1px solid #d5dde6; margin: 14pt 0; }
"""


def find_browser(explicit: str | None) -> str:
    for c in ([explicit] if explicit else []) + CANDIDATES:
        if c and (Path(c).exists() or shutil.which(c)):
            return shutil.which(c) or c
    sys.exit("no Chrome/Edge/Chromium found - pass --browser PATH")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser")
    ap.add_argument("--src", default=str(DOCS / "report.md"))
    ap.add_argument("--out", default=str(DOCS / "VitalWatch_Report.pdf"))
    args = ap.parse_args()

    md = Path(args.src).read_text(encoding="utf-8")
    body = markdown.markdown(md, extensions=["tables", "fenced_code", "toc", "sane_lists", "md_in_html"])
    html = f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>VitalWatch project report</title><base href='{DOCS.as_uri()}/'><style>{CSS}</style></head><body>{body}</body></html>"
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8", dir=DOCS) as fh:
        fh.write(html)
        tmp = Path(fh.name)
    try:
        subprocess.run(
            [find_browser(args.browser), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
             f"--print-to-pdf={args.out}", tmp.as_uri()],
            check=True, capture_output=True,
        )
    finally:
        tmp.unlink(missing_ok=True)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
