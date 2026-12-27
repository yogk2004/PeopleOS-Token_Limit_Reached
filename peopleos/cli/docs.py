"""`peopleos docs check|build-private`: link checking for the Markdown docs and the private PDFs.

`docs check` walks docs/*.md, README.md and private/*.md, follows every relative link and makes
sure the file exists and, when the link has a `#anchor`, that a heading with that GitHub-style
slug exists in the target. `docs build-private` turns each private guide into a PDF with
headless Chromium (Playwright, already a dev dependency): Markdown -> HTML (tables, fenced code,
a table of contents), Mermaid diagrams rendered in the page, screenshots embedded as data URIs
with numbered callouts, page numbers in the footer. No file leaves the machine except the
Mermaid script fetched from a pinned CDN URL; without network the diagrams fall back to code.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import typer
from rich.console import Console

docs_app = typer.Typer(help="Documentation: link check and private PDFs.", no_args_is_help=True)
console = Console()
REPO_ROOT = Path(__file__).resolve().parents[2]
PRIVATE_GUIDES = ("PERSONAL_GUIDE", "FEATURE_WALKTHROUGH", "DEMO_SCRIPT", "LEFTOVER_WORK")
MERMAID_CDN = "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_IMG = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_FENCE = re.compile(r"^```(\w+)\s*\n(.*?)^```\s*$", re.S | re.M)


# ---- slugs and link checking ---------------------------------------------------------------
def github_slug(heading: str, seen: dict[str, int] | None = None) -> str:
    """The anchor GitHub gives a heading: lowercase, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"`([^`]*)`", r"\1", heading)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    slug = text.replace(" ", "-")
    if seen is not None:
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        if n:
            slug = f"{slug}-{n}"
    return slug


def headings_of(path: Path) -> set[str]:
    seen: dict[str, int] = {}
    out: set[str] = set()
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING.match(line)
        if m:
            out.add(github_slug(m.group(2), seen))
        m2 = re.search(r'<a\s+(?:name|id)="([^"]+)"', line)
        if m2:
            out.add(m2.group(1))
    return out


@dataclass
class LinkReport:
    checked: int = 0
    problems: list[str] = field(default_factory=list)


def check_file(path: Path, report: LinkReport, cache: dict[Path, set[str]]) -> None:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = _FENCE.sub("", text)
    for m in list(_LINK.finditer(text)) + list(_IMG.finditer(text)):
        target = m.group(1) if m.re is _LINK else m.group(2)
        if re.match(r"^[a-z]+:", target) or target.startswith("//"):
            continue
        report.checked += 1
        file_part, _, anchor = target.partition("#")
        if file_part:
            dest = (path.parent / file_part).resolve()
            if not dest.exists():
                report.problems.append(f"{path.relative_to(REPO_ROOT)}: missing file {target}")
                continue
        else:
            dest = path.resolve()
        if anchor and dest.suffix.lower() == ".md":
            if dest not in cache:
                cache[dest] = headings_of(dest)
            if anchor not in cache[dest]:
                report.problems.append(
                    f"{path.relative_to(REPO_ROOT)}: no heading #{anchor} in {dest.relative_to(REPO_ROOT)}"
                )


@docs_app.command()
def check(
    include_private: bool = typer.Option(True, "--private/--no-private", help="also private/*.md"),
) -> None:
    """Check every relative link and #anchor in docs/, README.md and private/."""
    files = sorted((REPO_ROOT / "docs").glob("*.md"))
    if (REPO_ROOT / "README.md").exists():
        files.append(REPO_ROOT / "README.md")
    if include_private and (REPO_ROOT / "private").is_dir():
        files += sorted((REPO_ROOT / "private").glob("*.md"))
    report = LinkReport()
    cache: dict[Path, set[str]] = {}
    for f in files:
        check_file(f, report, cache)
    for p in report.problems:
        console.print(f"[red]x[/red] {p}")
    console.print(
        f"{len(files)} files, {report.checked} links checked, {len(report.problems)} problem(s)"
    )
    raise typer.Exit(1 if report.problems else 0)


# ---- Markdown -> HTML ---------------------------------------------------------------------
_CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
html { font-size: 10.5pt; }
body { font-family: "Segoe UI", "Helvetica Neue", Arial, sans-serif; color: #1f2430; line-height: 1.45; }
h1 { font-size: 24pt; margin: 0 0 4pt; color: #0f1b2d; }
h2 { font-size: 15pt; margin: 22pt 0 6pt; padding-bottom: 3pt; border-bottom: 1.5px solid #d9dee8; break-after: avoid; }
h3 { font-size: 12pt; margin: 14pt 0 4pt; break-after: avoid; }
h4 { font-size: 10.5pt; margin: 10pt 0 2pt; }
p, li { orphans: 3; widows: 3; }
a { color: #0b5fa5; text-decoration: none; }
code, pre { font-family: "Cascadia Mono", "JetBrains Mono", Consolas, monospace; font-size: 8.6pt; }
pre { background: #f4f6fa; border: 1px solid #e1e5ee; border-radius: 4px; padding: 7pt 9pt; white-space: pre-wrap; word-break: break-word; }
code { background: #f4f6fa; padding: 0 3px; border-radius: 3px; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0 10pt; font-size: 9pt; break-inside: auto; }
th, td { border: 1px solid #d9dee8; padding: 3pt 5pt; vertical-align: top; text-align: left; }
th { background: #eef2f8; }
tr { break-inside: avoid; }
blockquote { border-left: 3px solid #c9d2e3; margin: 6pt 0; padding: 2pt 10pt; color: #44506a; }
.subtitle { color: #5b6880; margin: 0 0 14pt; }
.toc { background: #f8fafc; border: 1px solid #e1e5ee; border-radius: 4px; padding: 8pt 14pt; margin: 10pt 0 18pt; }
.toc ul { margin: 2pt 0; padding-left: 14pt; }
.toc > ul > li { margin: 2pt 0; }
.mermaid { text-align: center; margin: 8pt 0 4pt; break-inside: avoid; }
.mermaid svg { max-width: 100%; height: auto; }
figure { margin: 10pt 0 14pt; break-inside: avoid; }
figure img { max-width: 100%; border: 1px solid #d9dee8; border-radius: 4px; display: block; }
figcaption { font-size: 9pt; color: #44506a; margin-top: 4pt; }
.shot { position: relative; display: inline-block; max-width: 100%; }
.shot img { display: block; }
.callout { position: absolute; width: 18px; height: 18px; margin: -9px 0 0 -9px; border-radius: 50%; background: #d6336c; color: #fff; font: 700 10px/18px Arial, sans-serif; text-align: center; box-shadow: 0 0 0 2px #fff; }
.legend { font-size: 9pt; margin: 4pt 0 0; padding-left: 0; list-style: none; columns: 2; column-gap: 18pt; }
.legend li { break-inside: avoid; margin: 1pt 0; }
.legend b { display: inline-block; width: 16px; height: 16px; border-radius: 50%; background: #d6336c; color: #fff; font: 700 9px/16px Arial, sans-serif; text-align: center; margin-right: 5px; }
.diagram-fallback { border-style: dashed; }
"""

_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<style>{css}</style></head><body>
{body}
<script>window.__mermaidDone = {no_mermaid};</script>
{mermaid_script}
</body></html>"""

_MERMAID_RUN = """<script src="__CDN__"></script>
<script>
(async () => {
  try {
    mermaid.initialize({ startOnLoad: false, theme: "neutral", securityLevel: "loose",
      flowchart: { htmlLabels: true, useMaxWidth: true }, er: { useMaxWidth: true }, sequence: { useMaxWidth: true } });
    await mermaid.run({ querySelector: ".mermaid" });
  } catch (e) { console.error("mermaid", e); }
  window.__mermaidDone = true;
})();
</script>""".replace("__CDN__", MERMAID_CDN)


def _data_uri(path: Path) -> str:
    kind = (
        "image/svg+xml"
        if path.suffix.lower() == ".svg"
        else f"image/{path.suffix.lower().lstrip('.').replace('jpg', 'jpeg')}"
    )
    return f"data:{kind};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def _callouts_html(spec: dict, base: Path, warnings: list[str]) -> str:
    img = base / str(spec.get("image", ""))
    if not img.exists():
        warnings.append(f"callouts image not found: {img}")
        return f"<p><em>Screenshot pending: {spec.get('image')}</em></p>"
    marks = "".join(
        f'<span class="callout" style="left:{float(i["x"])}%;top:{float(i["y"])}%">{i["n"]}</span>'
        for i in spec.get("items", [])
    )
    legend = "".join(f"<li><b>{i['n']}</b>{i['text']}</li>" for i in spec.get("items", []))
    caption = spec.get("caption", "")
    return (
        f'<figure><div class="shot"><img src="{_data_uri(img)}" alt="{caption}">{marks}</div>'
        f'<ol class="legend">{legend}</ol><figcaption>{caption}</figcaption></figure>'
    )


def render_html(md_path: Path, warnings: list[str]) -> tuple[str, str, bool]:
    """Return (title, html, has_mermaid) for one Markdown file."""
    import markdown

    text = md_path.read_text(encoding="utf-8")
    placeholders: dict[str, str] = {}
    has_mermaid = False

    def _fence(m: re.Match[str]) -> str:
        nonlocal has_mermaid
        lang, body = m.group(1), m.group(2)
        key = f"@@BLOCK{len(placeholders)}@@"
        if lang == "mermaid":
            has_mermaid = True
            placeholders[key] = (
                f'<div class="mermaid">{body.replace("&", "&amp;").replace("<", "&lt;")}</div>'
            )
            return f"\n{key}\n"
        if lang == "callouts":
            try:
                spec = json.loads(body)
            except json.JSONDecodeError as exc:
                warnings.append(f"{md_path.name}: bad callouts block: {exc}")
                return m.group(0)
            placeholders[key] = _callouts_html(spec, md_path.parent, warnings)
            return f"\n{key}\n"
        return m.group(0)

    text = _FENCE.sub(_fence, text)

    def _img(m: re.Match[str]) -> str:
        alt, src = m.group(1), m.group(2)
        if re.match(r"^[a-z]+:", src):
            return m.group(0)
        p = (md_path.parent / src).resolve()
        if not p.exists():
            warnings.append(f"{md_path.name}: image not found: {src}")
            return f"*Screenshot pending: `{src}`*"
        key = f"@@BLOCK{len(placeholders)}@@"
        placeholders[key] = (
            f'<figure><img src="{_data_uri(p)}" alt="{alt}"><figcaption>{alt}</figcaption></figure>'
        )
        return key

    text = _IMG.sub(_img, text)
    title_m = re.search(r"^#\s+(.+)$", text, re.M)
    title = title_m.group(1).strip() if title_m else md_path.stem.replace("_", " ").title()
    if "[TOC]" not in text and title_m:
        text = text[: title_m.end()] + "\n\n[TOC]\n" + text[title_m.end() :]
    html = markdown.markdown(
        text,
        extensions=["extra", "toc", "sane_lists", "codehilite"],
        extension_configs={
            "toc": {"toc_depth": "2-3", "title": "Contents"},
            "codehilite": {"guess_lang": False, "noclasses": True, "pygments_style": "friendly"},
        },
    )
    for key, block in placeholders.items():
        html = html.replace(f"<p>{key}</p>", block).replace(key, block)
    return title, html, has_mermaid


def build_pdf(md_path: Path, pdf_path: Path, warnings: list[str]) -> None:
    from playwright.sync_api import sync_playwright

    title, body, has_mermaid = render_html(md_path, warnings)
    page_html = _PAGE.format(
        title=title,
        css=_CSS,
        body=body,
        no_mermaid="false" if has_mermaid else "true",
        mermaid_script=_MERMAID_RUN if has_mermaid else "",
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(page_html, wait_until="load")
        try:
            page.wait_for_function("window.__mermaidDone === true", timeout=45_000)
        except Exception:  # noqa: BLE001 - offline or a broken diagram: keep the code block
            warnings.append(
                f"{md_path.name}: Mermaid did not finish (offline?); diagrams left as code"
            )
        footer = (
            '<div style="width:100%;font-size:8px;color:#5b6880;padding:0 16mm;display:flex;justify-content:space-between">'
            f"<span>{title} · TBO PeopleOS (private)</span>"
            '<span>page <span class="pageNumber"></span> of <span class="totalPages"></span></span></div>'
        )
        page.pdf(
            path=str(pdf_path),
            format="A4",
            print_background=True,
            display_header_footer=True,
            header_template="<span></span>",
            footer_template=footer,
            margin={"top": "16mm", "bottom": "18mm", "left": "0", "right": "0"},
        )
        browser.close()


def _open_with_default_app(path: Path) -> None:
    """Open a file with the desktop's default application on Windows, macOS or Linux."""
    if sys.platform == "win32":
        os.startfile(path)
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.run([opener, str(path)], check=False)


@docs_app.command("build-private")
def build_private(
    only: list[str] = typer.Option(None, "--only", help="guide name(s), e.g. DEMO_SCRIPT"),
    open_after: bool = typer.Option(False, "--open", help="open each PDF when done"),
) -> None:
    """Build private/<GUIDE>.pdf from private/<GUIDE>.md with headless Chromium."""
    private = REPO_ROOT / "private"
    names = list(only) if only else [n for n in PRIVATE_GUIDES if (private / f"{n}.md").exists()]
    if not names:
        console.print("[yellow]no private guides found (private/*.md)[/yellow]")
        raise typer.Exit(1)
    warnings: list[str] = []
    built: list[Path] = []
    for name in names:
        src = private / f"{name}.md"
        if not src.exists():
            console.print(f"[red]missing {src}[/red]")
            raise typer.Exit(1)
        dst = private / f"{name}.pdf"
        build_pdf(src, dst, warnings)
        built.append(dst)
        console.print(f"[green]built[/green] {dst} ({dst.stat().st_size // 1024} KB)")
    for w in warnings:
        console.print(f"[yellow]warning[/yellow] {w}")
    if open_after:
        for pdf in built:
            _open_with_default_app(pdf)


def register(app: typer.Typer) -> None:
    app.add_typer(docs_app, name="docs")
