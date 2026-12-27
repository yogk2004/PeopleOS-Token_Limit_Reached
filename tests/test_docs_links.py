"""The documentation is cross-linked: every relative link and #anchor in docs/ and README.md must
resolve, because the web app deep-links into these files (DocsLink) and the guides link each other."""

from __future__ import annotations

from pathlib import Path

from peopleos.cli.docs import LinkReport, check_file, github_slug, headings_of

ROOT = Path(__file__).resolve().parents[1]


def test_github_slugs_match_the_anchors_the_web_uses():
    assert github_slug("Field masking and reveal") == "field-masking-and-reveal"
    assert github_slug("Safe failure") == "safe-failure"
    assert (
        github_slug("Roles × data classes: who may do what")
        == "roles--data-classes-who-may-do-what"
    )
    assert github_slug("`peopleos docs` check") == "peopleos-docs-check"
    seen: dict[str, int] = {}
    assert github_slug("Step", seen) == "step"
    assert github_slug("Step", seen) == "step-1"


def test_headings_skip_fenced_code(tmp_path: Path):
    md = tmp_path / "a.md"
    md.write_text("# Title\n\n```bash\n# not a heading\n```\n\n## Real one\n", encoding="utf-8")
    assert headings_of(md) == {"title", "real-one"}


def test_public_docs_and_readme_have_no_broken_links():
    files = sorted((ROOT / "docs").glob("*.md"))
    if (ROOT / "README.md").exists():
        files.append(ROOT / "README.md")
    report = LinkReport()
    cache: dict[Path, set[str]] = {}
    for f in files:
        check_file(f, report, cache)
    assert report.checked > 0
    assert report.problems == [], "\n".join(report.problems)


def test_every_in_app_docs_link_targets_an_existing_heading():
    """DocsLink file="X.md" anchor="y" in web/src must point at a real heading."""
    import re

    pattern = re.compile(r'DocsLink file="([^"]+)"(?:\s+anchor="([^"]+)")?')
    missing: list[str] = []
    cache: dict[Path, set[str]] = {}
    for tsx in (ROOT / "web" / "src").rglob("*.tsx"):
        for file_name, anchor in pattern.findall(tsx.read_text(encoding="utf-8")):
            target = ROOT / "docs" / file_name
            if not target.exists():
                missing.append(f"{tsx.name}: docs/{file_name} does not exist")
                continue
            if anchor:
                cache.setdefault(target, headings_of(target))
                if anchor not in cache[target]:
                    missing.append(f"{tsx.name}: no heading #{anchor} in docs/{file_name}")
    assert missing == [], "\n".join(missing)


def test_the_docs_menu_in_the_app_shell_lists_existing_documents():
    """The shell's Docs menu (AppShell.tsx) names public documents by file; each must exist."""
    import re

    shell = (ROOT / "web" / "src" / "components" / "AppShell.tsx").read_text(encoding="utf-8")
    files = re.findall(r'file:\s*"([A-Z_]+\.md)"', shell)
    assert len(files) >= 6, "the Docs menu lists the main public documents"
    missing = [f for f in files if not (ROOT / "docs" / f).exists()]
    assert not missing, f"Docs menu entries without a file: {missing}"
    assert "INDEX.md" in files and "USER_GUIDE.md" in files and "DEVELOPER_GUIDE.md" in files


def test_every_pack_manifest_docs_link_resolves():
    """`PackManifest.docs` is shown to people as the pack's documentation link, so the file and
    the #anchor it names must exist (the docs checker scans Markdown, not manifests)."""
    import yaml

    manifests = sorted((ROOT / "packs").glob("*/pack.yaml"))
    assert manifests
    cache: dict[Path, set[str]] = {}
    for manifest in manifests:
        link = (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("docs") or ""
        if not link:
            continue
        path_part, _, anchor = link.partition("#")
        target = ROOT / path_part
        assert target.is_file(), f"{manifest}: docs file {path_part} is missing"
        if anchor:
            slugs = cache.setdefault(target, headings_of(target))
            assert anchor in slugs, f"{manifest}: no heading #{anchor} in {path_part}"
