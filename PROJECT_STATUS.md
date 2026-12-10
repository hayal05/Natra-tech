# Project Status

**Last updated:** 2026-12-10
**Overall:** Steps 1-10 approved. Step 11 (Final QA) done. Awaiting final sign-off.
**Lines used:** 1,786 / 3,000

## Progress
| # | Task | Status | Lines | Notes |
|---|------|--------|-------|-------|
| 1 | Foundation | Approved | 183 / ~200 | App factory, config, Neon db layer, schema, init script |
| 2 | Design system & layout | Approved | 245 / ~350 | Tokens, base layout, header/footer partials, mobile menu, reveal JS. Index is a temporary preview |
| 3 | Public pages | Approved | 233 / ~500 | Home, About, Services, Projects, Contact. Content lives in `app/content.py` (placeholder text) |
| 4 | Careers | Approved | 129 / ~250 | Job list, job detail, empty state, optional sample jobs (`--seed`). Verified on a local Postgres |
| 5 | Application flow | Approved | 150 / ~200 | Form, validation, CSRF, honeypot, success + failure states. Verified on a local Postgres |
| 6 | Admin auth | Approved | 193 / ~200 | Login/logout, hashed passwords, sessions, login lockout, `scripts/create_admin.py`. Verified on a local Postgres |
| 7 | Admin jobs | Approved | 206 / ~300 | Jobs list, create/edit, publish/unpublish, archive/restore, delete (archived only). 19 end-to-end checks pass on a local Postgres |
| 8 | Admin applications | Approved | 147 / ~300 | Dashboard stats + recent, list with search/job/status filters, newest/oldest sort, pagination (20/page), inline status updates. 23 end-to-end checks pass on a local Postgres |
| 9 | Polish & SEO | Approved | 140 / ~250 | Branded 400/403/404/405/500/503 pages, canonical + Open Graph + Twitter tags, JobPosting/Organization JSON-LD, robots.txt, sitemap.xml, security headers (CSP, HSTS in production), og.png, favicon. 26 end-to-end checks pass on a local Postgres. Also fixed a CSRF bug (empty token matched empty session token) |
| 10 | Deployment docs | Approved | 155 / ~150 | `README.md`: local setup, env vars, Neon, Render, UptimeRobot, post-launch checklist, troubleshooting |
| 11 | Final QA | Awaiting review | 0 net | 104 automated checks pass (public routes, SEO, headers, apply form + validation, CSRF, admin auth + lockout, jobs workflow, applications workflow, redirects, XSS escaping) on a stubbed database. Templates compile, all internal links and assets resolve, mobile CSS reviewed. Fixes: `COMPANY` now comes from `company.name`; stale admin docstring |

Status values: Not started · In progress · Awaiting review · Approved

## Decisions
- Max 3,000 lines total
- Build step by step; approval required between steps
- CSRF protection was built in Step 5 (public form needs it); Step 6 reuses it for admin forms
- Earlier quick draft (`tech_company_site.zip`) is reference only; steps are rebuilt cleanly

## Open items
- Render's default Python is now 3.14; `.python-version` pins 3.12 and `psycopg2-binary` is 2.9.11. If you change Python, re-check that every package in `requirements.txt` supports it
- Smoke test against the real Neon database still needed (SQL was only exercised against a stubbed database since Step 8). Real-browser checks now done in Chromium: no JS or CSP errors, mobile menu, forms, admin
- Minor: after a validation error the consent checkbox is unticked and must be re-checked
- Set `SITE_URL` (your real domain) in Render so canonical links, sitemap and social previews use it
- Check the site in a browser once: the Content-Security-Policy header could not be verified visually
- Run `scripts/init_db.py --seed` and `scripts/create_admin.py` once against the real Neon database and smoke-test it
- Logo: the wordmark is currently the text "Natra Technology" (no logo graphic yet)
- Still placeholder: email (`hello@company.com`) and social links (`#`); location is "Addis Ababa, Ethiopia", confirm it
- Project/portfolio content for Step 3

## Change log
- 2026-10-05: Spec reviewed, task schedule agreed, status document created
- 2026-10-05: Step 1 (Foundation) built; `/` and `/health` verified locally
- 2026-10-05: Step 1 approved; Step 2 (Design system & layout) built
- 2026-10-05: Step 2 approved; Step 3 (Public pages) built, all routes return 200
- 2026-10-05: Step 3 approved; Step 4 (Careers) built
- 2026-10-05: Step 4 approved; Step 5 (Application flow) built
- 2026-10-05: Step 5 approved; Step 6 (Admin auth) built
- 2026-10-05: Step 6 approved; Step 7 (Admin jobs) built; Steps 1-7 verified end to end on a local Postgres
- 2026-10-05: Step 7 approved; Step 8 (Admin applications) built
- 2026-10-05: Step 8 approved; Step 9 (Polish & SEO) built; fixed CSRF empty-token bypass found during testing
- 2026-10-05: Step 9 approved; Step 10 (Deployment docs) built
- 2026-10-05: Step 10 approved; Step 11 (Final QA) run, two small fixes applied
- 2026-10-05: Company name set to Natra Technology, phone set to +251 988 416 048; `og.png` label repainted
- 2026-10-05: Debug pass: fixed Render build failure risk (psycopg2-binary 2.9.9 had no wheels for Render's default Python 3.14; bumped to 2.9.11 and pinned Python 3.12); app now refuses to start in production without `DATABASE_URL`
- 2026-10-05: Real-browser pass (Chromium): fixed `main.js` crash on admin pages (null header), admin header and `.table-wrap` caused ~730px-wide admin pages on phones; 0 overflow across 112 page/width combinations (320-1440px)

- 2026-12-10: Licensing plan phase 1 (app integration, see the desktop app's docs/WEBSITE_INTEGRATION.md): added `app/license_v1.py` (activation key format v1: machine-code rule, build/sign/verify with the app's error codes), `scripts/generate_license_keys.py` (`--public-from-env` prints only the public key of the existing seed; `--new` makes a new pair), `tests/` (37 tests incl. the app's shared vectors). NOT wired into the routes yet: `app/licensing.py` still signs old `NATRA1.` keys until phases 2-4.
- 2026-12-10: Licensing plan phase 2 (W-03, W-27): `database/schema.sql` extends `license_requests` and adds `licenses`, `license_audit`, `rate_limits`. Tested on PostgreSQL 16 (fresh and upgraded database, run repeatedly; old web request/approve/reject flow still works); `tests/test_schema.py` needs `TEST_DATABASE_URL` (CI provides it). Owner step: run `python scripts/init_db.py` against Neon. Routes do not use the new columns yet. Phase 3 must handle app requests on the admin pages (no name/email/proof) and block the old `NATRA1.` approval for them; remove `licensing.ensure_table()` (old table shape).
- 2026-12-10: Licensing plan phase 3 (W-04..W-09, W-28): `POST /api/license/requests` and `/api/license/status` (`app/routes/api_licenses.py`, `app/app_requests.py`, `app/ratelimit.py`); admin pages show app requests (reject only until phase 4); `licensing.ensure_table()` removed, so `init_db.py` MUST run before this is deployed. 53 tests pass on PostgreSQL 16 (UTF-8). Not yet verified on Render: that `CF-Connecting-IP` carries the visitor address. Next: phase 4 (approve and sign v1 keys).
- 2026-12-10: Licensing plan phase 4 (W-11..W-16, W-18, W-19, W-29; W-17 partly): `app/license_issue.py` holds every admin action, each in ONE transaction with its audit row: approve (build, sign, self-verify, store in `licenses`, status `approved`), reject (reason required), paid tick, revoke, renew. Approval needs a screenshot AND the paid tick, or an override with a note (audit only, the customer never sees it). Expiry date is typed per key (blank = perpetual; end of that day UTC; must be future and within 10 years). Approve is idempotent. Daily cap `LICENSE_DAILY_CAP` (default 20). The old `NATRA1.` signer and `licensing.review` are deleted; old approvals show as "old key format" and can be re-issued as v1; the customer status page never shows a `NATRA1.` key. Admin pages: checks list, search, paid button, expiry, issued keys with revoke/renew, history. App requests can now be approved (with the override, until phase 5 adds the "Add proof" form). Fixed: the "newest key" lookups tie-break on `created_at` (two keys issued in the same second). 79 tests pass on PostgreSQL 16 (26 new in `tests/test_license_admin.py`; shared harness moved to `tests/support.py`); mutation-checked (paid gate, idempotency, daily cap, double revoke, renew order). Owner steps before this is used for real: set `NATRA_LICENSE_PRIVATE_KEY` (and optionally `NATRA_LICENSE_KID`, default `k1`) on Render; run `python scripts/init_db.py` if not done. NOT done: W-10 (2FA), W-17 owner notification (only a log line `license issued: ...` in the Render logs; no email sender exists), revocation reaching the app (phase 6, W-31). Next: phase 5 (W-30, public pages).
- 2026-12-10: Licensing plan phase 5 (W-30): the web request form now takes the app's machine code (same normalization: lowercase, spaces and dashes are tidied; anything else is refused with a readable sentence), the product is fixed to `natra-restaurant` (no product field), an optional restaurant name becomes the name inside the key, the screenshot stays required, and the form is limited to 10 submissions per address per hour. NEW `/license/proof` ("Add proof": request id + status token + screenshot) turns an app-made `awaiting_proof` request into `pending`; wrong id or token gets one same answer, attempts are limited (20/hour per address, 10/hour per id), proof can be added only once and never after review. The status page shows the request id and status token with Copy buttons (for the app's "I already have a request" path), the "Add proof" form while a request waits for proof, and the activation key in a read-only wrapped box with a Copy button (`static/js/license.js`, allowed by the CSP). Sequential row ids are no longer shown to customers. 97 tests pass on PostgreSQL 16 (18 new in `tests/test_license_web.py`), mutation-checked. Not done: no captcha on the web form (none exists on the site; the per-address limit is the only brake), not looked at in a real browser yet (layout of the new status/proof pages and the Copy button). Next: phase 6 (optional revocation mirror, W-31) or phase 7 (W-32: hardening and the real Neon smoke test).

