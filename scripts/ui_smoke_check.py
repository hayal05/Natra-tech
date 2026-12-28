"""Static UI regression checks; safe without a database or production secrets.

Run: python scripts/ui_smoke_check.py
Requires: Flask/Jinja2 (pip install -r requirements.txt).
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, meta

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"
STATIC = ROOT / "static"
EXPECTED_ADMIN_LINKS = (
    "/admin/dashboard", "/admin/applications", "/admin/jobs",
    "/admin/content", "/admin/licenses", "/admin/videos", "/admin/logout",
)
EXPECTED_PUBLIC_LINKS = ("/about", "/services", "/projects", "/careers", "/contact")
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
             "meta", "param", "source", "track", "wbr"}


def check_html_balance(path: Path, source: str) -> None:
    # Structural check only; Jinja conditional branches are checked by template compilation.
    stack: list[str] = []
    for match in re.finditer(r"</?([a-z][\w:-]*)\b[^>]*>", source, flags=re.I | re.S):
        tag, raw = match.group(1).lower(), match.group()
        if tag in VOID_TAGS or raw.rstrip().endswith("/>"):
            continue
        if raw.startswith("</"):
            if not stack or stack[-1] != tag:
                raise AssertionError(f"{path}: unexpected </{tag}> after {stack[-1] if stack else 'nothing'}")
            stack.pop()
        else:
            stack.append(tag)
    if stack:
        raise AssertionError(f"{path}: unclosed tags: {stack}")


def check_about_render(env: Environment) -> None:
    # A template can compile yet fail at render time: content is a dict, and
    # Jinja's dot lookup resolves "values" to dict.values instead of the JSON key.
    template = env.get_template("about.html")
    content = {
        "about_title": "Built to", "about_accent": "last.",
        "about_description": "A technology company.",
        "about_image": "", "stats": [{"value": "50+", "label": "Projects delivered"}],
        "mission_title": "Our mission", "mission_description": "Build useful products.",
        "vision_title": "Our vision", "vision_description": "Set the standard.",
        "values": [{"title": "Craft <care>", "description": "Attention to detail."},
                   {"title": "Ownership", "description": "Take responsibility."}],
        "cta_title": "Have something in", "cta_accent": "mind?",
    }
    context = {
        "company": {"name": "Natra Technology"}, "now_year": 2026,
        "request": SimpleNamespace(path="/about"),
        "site_url": lambda: "http://localhost",
        "url_for": lambda endpoint, **kwargs: "/static/" + kwargs["filename"],
    }
    rendered = template.render(content=content, **context)
    assert 'id="values-title"' in rendered, "About values section missing"
    assert rendered.count('class="nt-value-card nt-value-card-v2"') == 2
    assert "Craft &lt;care&gt;" in rendered and "Take responsibility." in rendered
    assert 'class="nt-about-art"' in rendered
    assert "Projects delivered" in rendered

    # Admins can remove all values/highlights or supply their own company photo.
    empty = {**content, "values": [], "stats": [], "about_image": "/static/images/natra-logo.jpg"}
    rendered = template.render(content=empty, **context)
    assert 'id="values-title"' not in rendered
    assert 'aria-label="Company highlights"' not in rendered
    assert 'src="/static/images/natra-logo.jpg" alt="Natra Technology company photo"' in rendered


def main() -> None:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    templates = sorted(TEMPLATES.rglob("*.html"))
    assert templates, "No HTML templates found"
    for path in templates:
        name = str(path.relative_to(TEMPLATES))
        src = path.read_text(encoding="utf-8")
        ast = env.parse(src)
        for referenced in meta.find_referenced_templates(ast):
            if referenced is not None:
                assert (TEMPLATES / referenced).is_file(), f"{name}: missing {referenced}"
        check_html_balance(path, src)

    for path in templates:
        src = path.read_text(encoding="utf-8")
        for asset in re.findall(r"filename=['\"](css/[^'\"]+|js/[^'\"]+)['\"]", src):
            assert (STATIC / asset).is_file(), f"{path.name}: missing static asset {asset}"

    admin = (TEMPLATES / "admin/layout.html").read_text(encoding="utf-8")
    public = (TEMPLATES / "partials/header.html").read_text(encoding="utf-8")
    assert all(route in admin for route in EXPECTED_ADMIN_LINKS), "Admin navigation route missing"
    assert all(route in public for route in EXPECTED_PUBLIC_LINKS), "Public navigation route missing"
    assert 'name="csrf_token"' in admin and 'action="/admin/logout"' in admin
    form = (TEMPLATES / "partials/apply_form.html").read_text(encoding="utf-8")
    for field in ("csrf_token", "full_name", "phone", "consent", "website"):
        assert f'name="{field}"' in form, f"Application form missing {field}"
    assert 'action="/apply/{{ job.slug }}"' in form

    check_about_render(env)

    print(f"PASS: compiled {len(templates)} Jinja templates, checked local CSS/JS assets, "
          "navigation, HTML structure, application safety fields, and populated/empty About page rendering.")


if __name__ == "__main__":
    main()
