"""Real-browser smoke test of the web UI (Playwright + headless Chromium against an in-process server).

Node tests drive the modules against a DOM stub; this loads the actual page so module wiring, the
service worker, CSS-hidden elements and real event dispatch are exercised together. Skipped when the
`browser` dependency group is not installed (uv sync --group browser); `ci.ps1 -Mode full` installs it.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from tests.helpers.master_worker import seed_master_lease, seed_queued_task  # noqa: E402
from tqdaemon.web import make_handler  # noqa: E402
from tqdaemon.web.responses import BoundedThreadingHTTPServer  # noqa: E402


@pytest.fixture
def ui_url(tmp_path: Path):
    from tqdaemon.db import open_db

    db_path = tmp_path / "queue.db"
    db = open_db(db_path)
    seed_master_lease(db)
    for tid in ("alpha", "beta"):
        seed_queued_task(db, project="demo", task_id=tid, dispatch="local")
    db.commit()
    handler = make_handler(db, {}, {}, lambda: {}, db_path, "127.0.0.1")
    server = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    db.close()


@pytest.fixture
def page():
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as exc:  # browser binary not installed for this playwright version
            pytest.skip(f"chromium unavailable: {exc}")
        ctx = browser.new_context(service_workers="block")
        pg = ctx.new_page()
        pg.set_default_timeout(15000)
        yield pg
        browser.close()


@pytest.mark.timing  # flaked under a loaded parallel lane; passes alone
def test_queue_tabs_drawer_and_every_page_render_without_page_errors(ui_url, page):
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
    page.on("console", lambda msg: errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None)

    page.goto(ui_url + "/?page=queue")
    # Wait on DOM state, not wait_for_function: the page CSP (script-src 'self') forbids its in-page eval,
    # and CSP violations should surface as console errors rather than be bypassed.
    row = page.locator("#queue-tbody tr", has_text="alpha").first
    row.wait_for()
    assert page.locator("#queue-tbody tr", has_text="beta").count() >= 1

    # Drawer opens from the task cell (delegated data-click handlers, real event dispatch).
    row.locator(".task-cell .task-id-mono").click()  # not the copy icon: button clicks are ignored by design
    page.wait_for_selector("#tq-drawer.open, #tq-drawer[aria-hidden='false'], #tq-drawer-back:not([hidden])")
    assert "alpha" in page.inner_text("#tq-drawer")
    page.keyboard.press("Escape")

    # Every main tab loads without throwing.
    for section, tabs in (
        ("history", ("history", "tasks")),
        ("timeline", ("timeline", "deps", "groups", "schedule")),
        ("messages", ("messages", "alerts")),
        ("machine", ("resources", "workers", "usage", "steering")),
        ("more", ("audit", "api", "docs")),
    ):
        page.locator(f'#side-nav button[data-nav="{section}"]').click()
        page.wait_for_selector(f"#{tabs[0]}.page.active")
        assert page.locator("#page-tabs button:visible").count() == len(tabs)
        for tab in tabs:
            page.locator(f'#page-tabs button[data-tab="{tab}"]').click()
            page.wait_for_selector(f"#{tab}.page.active")

    # Machine: gauges render and the Fits-now strip fills from /api/plan.
    page.locator('#side-nav button[data-nav="machine"]').click()
    page.wait_for_selector('#gauges [data-gauge="cpu"]')
    page.wait_for_selector("#fits-now:not([hidden])", timeout=60_000)  # slow under load
    assert "demo/" in page.inner_text("#fits-now")

    real = [e for e in errors if "favicon" not in e]
    assert real == [], real


def test_auth_required_returns_401_without_token(tmp_path: Path, page):
    """F-293: with auth_token set, unauthenticated /api/status is 401 (not a blank offline UI)."""
    from tqdaemon.db import open_db, set_config

    db_path = tmp_path / "queue.db"
    db = open_db(db_path)
    seed_master_lease(db)
    set_config(db, "auth_token", "smoke-secret")
    set_config(db, "require_token_local", 1)
    db.commit()
    handler = make_handler(db, {}, {}, lambda: {}, db_path, "127.0.0.1")
    server = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/status"
        resp = page.request.get(url)
        assert resp.status == 401
    finally:
        server.shutdown()
        server.server_close()
        db.close()


def test_approve_button_grants_a_start(ui_url, tmp_path: Path, page):
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "queue.db")
    db.execute("UPDATE tasks SET requires_approval=1, last_error_code='tq.block.approval' WHERE task_id='alpha'")
    db.commit()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(ui_url + "/?page=queue")
    row = page.locator("#queue-tbody tr", has_text="alpha").first
    row.get_by_role("button", name="Approve").click()
    page.get_by_role("button", name="Approve").last.click()  # the confirm dialog
    page.get_by_text("Approved", exact=True).first.wait_for()
    assert db.execute("SELECT approved FROM tasks WHERE task_id='alpha'").fetchone()[0] == 1
    # The panel's Approve button shows only for a task that waits for approval.
    page.locator("#queue-tbody tr", has_text="beta").first.locator(".task-id-mono").click()
    assert not page.locator("#tq-drawer-approve").is_visible()
    assert errors == []
    db.close()
