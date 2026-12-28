"""Browser regression checks for the public licensing portal (no database/secrets).

Run after installing the app requirements and Playwright:
    python -m pip install playwright
    python -m playwright install chromium
    python scripts/license_responsive_check.py

Use --render-only to check the templates without Playwright.
"""
import argparse
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://localhost"
REQUEST_ID = "a" * 32
TOKEN = "T" * 43
KEY = "NT1." + "K" * 420
VIEWPORTS = [(280, 653), (320, 568), (360, 800), (390, 844), (568, 320), (679, 900),
             (680, 900), (768, 1024), (1024, 768), (1100, 800), (1101, 800),
             (1440, 900), (1920, 1080), (2560, 1440)]


def fixtures():
    """Render the production templates with synthetic request/status values."""
    env = Environment(loader=FileSystemLoader(ROOT / "templates"),
                      autoescape=select_autoescape())
    env.globals.update(
        company={"name": "Natra Technology"},
        now_year=2026,
        site_url=lambda: ORIGIN,
        csrf_token=lambda: "test-csrf",
        url_for=lambda endpoint, **kwargs: (
            "/static/" + kwargs["filename"] if endpoint == "static" else "/license/proof"
        ),
    )

    def render(template, path, **context):
        return env.get_template("licenses/" + template + ".html").render(
            request=SimpleNamespace(path=path, form={}), **context)

    pages = {
        "/license/request": render("request", "/license/request", error=None),
        "/license/request-error": render("request", "/license/request",
                                        error="Invalid payment reference: " + "x" * 160),
        "/license/proof": render("proof", "/license/proof", error=None),
        "/license/proof-error": render("proof", "/license/proof", error="Invalid request id: " + "x" * 128),
    }
    for name, status, legacy, key in (
        ("pending", "pending", False, None),
        ("awaiting", "awaiting_proof", False, None),
        ("approved", "approved", False, KEY),
        ("legacy", "approved", True, None),
        ("no-key", "approved", False, None),
        ("rejected", "rejected", False, None),
    ):
        path = "/license/status/" + name
        pages[path] = render(
            "status", path, token=TOKEN,
            item=dict(status=status, restaurant="N" * 100, hardware_id="7K2M-9QXD-4TPA-H3WZ",
                      admin_note="Reference: " + "x" * 150, public_id=REQUEST_ID,
                      legacy=legacy, license_key=key),
        )
    return pages


def assert_fits(page, width, path):
    """Catch layout overflow, including individual controls or clipped cards."""
    overflow = page.evaluate("""() => {
      const width = document.documentElement.clientWidth;
      const outside = [...document.querySelectorAll(
        '.license-container, .license-portal .card, .license-portal h1, '
        + '.license-portal label, .license-portal input:not([type="hidden"]), '
        + '.license-portal textarea, .license-portal .btn, .site-header .logo, '
        + '.site-header .nav-toggle, .site-header .nav-link, .site-header .nav-actions .btn, '
        + '.site-footer .footer-links, .site-footer .logo'
      )].filter(el => {
        const style = getComputedStyle(el), r = el.getBoundingClientRect();
        return style.visibility !== 'hidden' && r.width > 0 &&
               (r.left < -1 || r.right > width + 1);
      }).map(el => el.id || el.className || el.tagName);
      return [document.scrollingElement.scrollWidth - width, outside];
    }""")
    assert overflow[0] <= 1 and not overflow[1], (width, path, overflow)
    for control in page.locator(".license-portal .btn").all():
        assert control.bounding_box()["height"] >= 44, (width, path, "small button")
    for field in page.locator(".license-portal textarea").all():
        assert field.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1"), (
            width, path, "horizontal key scroll")


def check_rendered(pages):
    for path, html in pages.items():
        assert 'css/license-portal.css' in html, path
        assert 'name="robots" content="noindex, nofollow"' in html, path
        assert 'content="width=device-width, initial-scale=1"' in html, path
    for path, fields in (
        ("/license/request", ("csrf_token", "customer_name", "customer_email", "restaurant",
                              "machine_code", "payment_note", "payment_proof")),
        ("/license/proof", ("csrf_token", "request_id", "status_token", "payment_proof")),
        ("/license/status/awaiting", ("csrf_token", "request_id", "status_token", "payment_proof")),
    ):
        for field in fields:
            assert f'name="{field}"' in pages[path], (path, field)
        assert 'enctype="multipart/form-data"' in pages[path], path
    assert 'role="alert"' in pages["/license/request-error"]
    assert 'role="alert"' in pages["/license/proof-error"]
    assert 'action="/license/proof"' in pages["/license/status/awaiting"]
    assert KEY in pages["/license/status/approved"]
    for path, html in pages.items():
        if path != "/license/status/approved":
            assert KEY not in html
    assert 'data-copy-from="req-id"' in pages["/license/status/pending"]
    assert 'data-copy-from="req-token"' in pages["/license/status/pending"]
    print(f"PASS: rendered {len(pages)} public license portal states.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render-only", action="store_true", help="Render fixtures without a browser")
    args = parser.parse_args()
    pages = fixtures()
    check_rendered(pages)
    if args.render_only:
        return

    from playwright.sync_api import sync_playwright

    def serve(route):
        url = urlparse(route.request.url)
        if url.netloc != "localhost":
            route.abort()  # Do not fetch third-party fonts/services.
        elif url.path in pages:
            route.fulfill(status=200, content_type="text/html; charset=utf-8",
                          body=pages[url.path])
        elif url.path.startswith("/static/"):
            asset = (ROOT / url.path.lstrip("/")).resolve()
            if asset.is_relative_to(ROOT / "static") and asset.is_file():
                route.fulfill(path=asset)
            else:
                route.fulfill(status=404)
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
        context.route("**/*", serve)
        page = context.new_page()
        for width, height in VIEWPORTS:
            page.set_viewport_size({"width": width, "height": height})
            for path in pages:
                page.goto(ORIGIN + path)
                assert page.locator(".license-portal").count() == 1
                assert_fits(page, width, path)
                if path == "/license/request":
                    first = page.locator("#customer_name").bounding_box()
                    second = page.locator("#customer_email").bounding_box()
                    assert (abs(first["y"] - second["y"]) < 1) == (width >= 680)
                    page.locator("#payment_proof").set_input_files({
                        "name": "payment-" + "x" * 100 + ".png",
                        "mimeType": "image/png", "buffer": b"test",
                    })
                    assert_fits(page, width, path)
                    assert page.locator("#payment_proof").evaluate(
                        "(el) => el.files.length === 1")
                    if width <= 1100:
                        toggle = page.locator(".nav-toggle")
                        toggle.click()
                        assert toggle.get_attribute("aria-expanded") == "true"
                        assert_fits(page, width, path)
                        page.keyboard.press("Escape")
                        assert toggle.get_attribute("aria-expanded") == "false"
            print(f"PASS: {width}x{height} ({len(pages)} page states)")

        for width in (320, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            for path, pairs in (
                ("/license/status/approved", [("license-key", KEY)]),
                ("/license/status/pending", [("req-id", REQUEST_ID), ("req-token", TOKEN)]),
            ):
                page.goto(ORIGIN + path)
                for field, expected in pairs:
                    button = page.locator(f'[data-copy-from="{field}"]')
                    button.click()
                    page.wait_for_function(
                        "(id) => document.querySelector('[data-copy-from=\"' + id + '\"]').textContent.includes('Copied')",
                        arg=field,
                    )
                    assert page.evaluate("navigator.clipboard.readText()") == expected
        browser.close()
    print("PASS: responsive layout, navigation, file selection and full-value copying.")


if __name__ == "__main__":
    main()
