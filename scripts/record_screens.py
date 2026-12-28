"""Make the pictures for the README and tqdaemon.dev from invented data.

The web UI runs inside this script on a throw-away database and an invented computer (16 cores, 64 GB, 12 GB GPU), so
no picture can show the live queue, real projects or this machine. Needs the ``browser`` dependency group.

    uv run --group browser python scripts/record_screens.py [--force | --check] [--only NAME ...]

Writes docs/assets/screens/*.png, docs/assets/demo.gif, docs/assets/social.jpg and the copies in site/. Without --force it does nothing
when neither the UI nor this script changed; --check only says whether the pictures are current (exit 1 when not).

Example: uv run --group browser python scripts/record_screens.py --force --only queue why
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import platform
import random
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "docs" / "assets"
SCREENS = ASSETS / "screens"
SITE = ROOT / "site"
STAMP = SCREENS / "screens.sha"
CARDS = ROOT / "fixtures" / "demo" / "cards.html"
GIB = 1024**3
MIN, HOUR, DAY = 60, 3600, 86400

CORES, RAM, VRAM, RAM_USED = 16, 64.0, 12.0, 41.0
GPU = {"index": 0, "name": "Example GPU 12 GB", "vram_gib": VRAM, "vram_used_gib": 10.2, "util_pct": 93.0}

# project, task, status, minutes since start (running), % done, cores, RAM, VRAM, started by, waits for, usual minutes
RUNNING = [
    ("web-shop", "build-release", 23, 62, 8, 12, 0, "Claude", 37),
    ("ml-lab", "train-small", 68, 38, 2, 10, 10, "you", 178),
    ("web-shop", "test-suite", 13, 81, 4, 6, 0, "Claude", 16),
]
QUEUED = [
    ("ml-lab", "evaluate", 2, 8, 6, "you", ["train-small"], 35),
    ("video", "render-intro", 2, 8, 6, "you", [], 35),
    ("web-shop", "deploy-check", 1, 2, 0, "Claude", ["build-release", "test-suite"], 12),
    ("video", "render-outro", 2, 8, 6, "you", [], 40),
    ("data", "weekly-report", 2, 4, 0, "you", [], 25),
    ("ml-lab", "export-model", 2, 6, 0, "you", ["evaluate"], 10),
    ("video", "encode-all", 6, 8, 0, "you", ["render-intro", "render-outro"], 90),
]
# project, task, cores, VRAM, minutes per run, runs a day
HISTORY = [
    ("web-shop", "build-release", 8, 0, 38, 3),
    ("web-shop", "test-suite", 4, 0, 17, 5),
    ("web-shop", "deploy-check", 1, 0, 12, 2),
    ("ml-lab", "train-small", 2, 10, 180, 1),
    ("ml-lab", "evaluate", 2, 6, 35, 1),
    ("video", "render-intro", 2, 6, 35, 1),
    ("video", "render-outro", 2, 6, 40, 1),
    ("data", "weekly-report", 2, 0, 25, 1),
    ("ml-lab", "export-model", 2, 0, 10, 1),
    ("video", "encode-all", 6, 0, 90, 1),
    ("data", "import-prices", 2, 0, 20, 2),
]
TEXT = {
    "build-release": "Release build of the shop",
    "test-suite": "All 1,840 tests",
    "deploy-check": "Check the release before it goes out",
    "train-small": "Train the small model",
    "evaluate": "Compare the new model with the old one",
    "export-model": "Pack the model for the app",
    "render-intro": "Intro in 4K",
    "render-outro": "Outro in 4K",
    "encode-all": "Encode both clips",
    "weekly-report": "Sales of the week",
    "import-prices": "Prices from the suppliers",
    "nightly-report": "Sales of the day",
}


def inputs_hash() -> str:
    h = hashlib.sha256()
    for p in [*sorted((ROOT / "tqdaemon" / "static").rglob("*")), CARDS, Path(__file__)]:
        if p.is_file() and "__pycache__" not in p.parts and p.name != "en-XX.json":  # test locale, not in git
            h.update(p.relative_to(ROOT).as_posix().encode())
            h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat()


def hardware() -> dict[str, Any]:
    gpu = {"name": GPU["name"], "mem_total_gib": VRAM, "mem_used_gib": 10.2, "util_pct": 93, "temp_c": 68}
    return {
        "cpu_temp_c": 61.0,
        "cpu_freq_mhz": 4200,
        "cpu_physical_cores": CORES,
        "cpu_logical_cores": CORES,
        "cpu_util_pct": 84.0,
        "cpu_per_core_pct": [84.0] * CORES,
        "cpu_cores_real": float(CORES),
        "cpu_model": "Example 16-core",
        "ram_total_gib": RAM,
        "ram_used_gib": RAM_USED,
        "ram_available_gib": RAM - RAM_USED,
        "ram_pct": 64.0,
        "gpu": [gpu],
        "host": {},
        "os": "Example",
        "arch": "x86_64",
    }


def invented_computer(stack: ExitStack) -> None:
    """Every place that asks for the hardware gets the example computer."""
    import psutil

    from tqdaemon import resources
    from tqdaemon.web import hardware as hw
    from tqdaemon.web import routes_read

    vm = SimpleNamespace(
        total=RAM * GIB,
        used=RAM_USED * GIB,
        available=(RAM - RAM_USED) * GIB,
        free=(RAM - RAM_USED) * GIB,
        percent=64.0,
    )
    probe = SimpleNamespace(ok=True, gpus=[dict(GPU)], error=None, nvidia_smi_path=None)
    for target, name, value in (
        (psutil, "virtual_memory", lambda: vm),
        (psutil, "cpu_count", lambda logical=True: CORES),
        (psutil, "cpu_percent", lambda interval=None, percpu=False: [84.0] * CORES if percpu else 84.0),
        (psutil, "disk_partitions", lambda all=False: []),
        (os, "cpu_count", lambda: CORES),
        (platform, "processor", lambda: "Example 16-core"),
        (platform, "node", lambda: "workstation"),
        (socket, "gethostname", lambda: "workstation"),
        (resources, "probe_gpus", lambda *a, **k: probe),
        (resources, "probe_gpu_processes", list),
        (resources, "_SYS_CACHE", (0.0, {})),
        (hw, "_get_hardware_data", hardware),
        (routes_read, "git_sha", lambda: "unknown"),
    ):
        stack.enter_context(mock.patch.object(target, name, value))
    for mod in ("handler", "responses", "routes_read"):
        module = __import__(f"tqdaemon.web.{mod}", fromlist=["x"])
        if hasattr(module, "_get_hardware_data"):
            stack.enter_context(mock.patch.object(module, "_get_hardware_data", hardware))


def add_task(db: sqlite3.Connection, now: float, project: str, task: str, status: str, res: tuple, by: str, **kw: Any):
    cores, ram, vram = res
    row = {
        "project": project,
        "task_id": task,
        "status": status,
        "command": "python",
        "description": TEXT[task],
        "resources": json.dumps({"cpu_cores": cores, "ram_gib": ram, "gpu_vram_gib": vram}),
        "enqueued_at": iso(now - 2 * HOUR),
        "updated_at": iso(now - 60),
        "started_by": by,
        "priority": 50,
        **kw,
    }
    db.execute(f"INSERT INTO tasks ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))


def add_run(db: sqlite3.Connection, **row: Any) -> int:
    cur = db.execute(f"INSERT INTO runs ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    return int(cur.lastrowid or 0)


def tests_log(path: Path, minutes: float, full: float, seed: int) -> None:
    """A test run that prints how many tests passed; ``full`` = minutes until all 1,840 are done."""
    rnd = random.Random(seed)  # noqa: S311 - picture data
    done, lines = 0.0, []
    for i in range(int(minutes * 6) + 1):
        done = max(done, min(1840.0, 1840 * (i / 6 / full) ** 1.05 + rnd.uniform(-14, 14)))
        lines.append(f'TQ_METRIC {{"tests_passed": {int(max(0, done))}, "tests_failed": 0}}')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def stored_series(log: Path, start: float) -> dict[str, Any]:
    """The last 60 values, as the daemon keeps them for the small curve."""
    rows = [json.loads(line.split(" ", 1)[1]) for line in log.read_text(encoding="utf-8").splitlines()]
    points = [[start + i * 10, r["tests_passed"]] for i, r in enumerate(rows)][-60:]
    return {"tests_passed": rows[-1]["tests_passed"], "_series": {"tests_passed": points}}


def seed(db: sqlite3.Connection, home: Path, now: float) -> dict[str, int]:
    """Two weeks of work of four invented projects."""
    rnd = random.Random(7)  # noqa: S311 - picture data
    logs = home / "logs"
    logs.mkdir()
    ids: dict[str, int] = {}
    known = {t[1] for t in (*RUNNING, *QUEUED)}
    for project, task, cores, vram, minutes, per_day in HISTORY:
        if task not in known:
            res = (cores, 4, vram)
            add_task(db, now, project, task, "completed", res, "you", updated_at=iso(now - 3 * HOUR))
        for day in range(14, 0, -1):
            for n in range(per_day):
                start = now - day * DAY + n * 4 * HOUR + rnd.uniform(0, 2) * HOUR
                if day == 1:  # the last hours are what the timeline shows
                    start = now - 22 * HOUR + n * 4 * HOUR + (hash_of(task) % 90) * MIN
                dur = minutes * MIN * rnd.uniform(0.92, 1.12) * (1.15 if day > 7 else 1.0)
                if start + dur > now - 5 * MIN:
                    continue
                run = {
                    "project": project,
                    "task_id": task,
                    "started_at": iso(start),
                    "finished_at": iso(start + dur),
                    "status": "completed",
                    "exit_code": 0,
                    "progress_pct": 100.0,
                    "wall_sec": int(dur),
                    "peak_ram_gib": 4.0,
                    "peak_vram_gib": float(vram),
                    "cpu_seconds": dur * cores * 0.85,
                    "gpu_busy_seconds": dur * (0.9 if vram else 0.0),
                }
                if task == "test-suite" and day == 1:
                    log = logs / f"test-suite-{n}.log"
                    tests_log(log, 19, 19, 3)
                    run |= {"log_path": str(log), "wall_sec": 19 * MIN, "finished_at": iso(start + 19 * MIN)}
                    run["metrics_json"] = json.dumps(stored_series(log, start))
                ids[f"{task}@{day}.{n}"] = add_run(db, **run)
                spread_usage(db, project, start, dur, cores * 0.85, 0.9 if vram else 0.0, vram)
    for project, task, ago, pct, cores, ram, vram, by, _usual in RUNNING:
        add_task(db, now, project, task, "running", (cores, ram, vram), by)
        start = now - ago * MIN
        run = {
            "project": project,
            "task_id": task,
            "started_at": iso(start),
            "status": "running",
            "progress_pct": float(pct),
            "peak_ram_gib": ram * 0.8,
            "peak_vram_gib": float(vram),
            "last_log_line": f"({pct}.0%)",
        }
        timing = {"pct": float(pct), "wall": ago * MIN, "rate": (100 - pct) and pct / (ago * MIN), "at": now - 5}
        metrics: dict[str, Any] = {"_progress": timing}
        if task == "test-suite":
            log = logs / "test-suite.log"
            tests_log(log, ago, 16, 5)
            run["log_path"] = str(log)
            metrics |= stored_series(log, start)
        run["metrics_json"] = json.dumps(metrics)
        ids[task] = add_run(db, **run)
        db.execute("UPDATE tasks SET last_run_id = ? WHERE project = ? AND task_id = ?", (ids[task], project, task))
        for ts in range(int(start), int(now), 30):
            db.execute(
                "INSERT INTO resource_history (run_id, ts, cpu_pct, ram_gib, vram_gib, gpu_util_pct) VALUES (?,?,?,?,?,?)",
                (ids[task], ts, cores * 85, ram * 0.8, vram, 93.0 if vram else 0.0),
            )
    for i, (project, task, cores, ram, vram, by, deps, _usual) in enumerate(QUEUED):
        gpu = bool(vram) and not deps
        add_task(
            db,
            now,
            project,
            task,
            "queued",
            (cores, ram, vram),
            by,
            depends_on=json.dumps(deps),
            enqueued_at=iso(now - HOUR + i * 60),
            last_error_code="tq.block.deps" if deps else "tq.block.resources" if gpu else None,
            block_reason=f"GPU: need {10.2 + vram:.1f} GiB (live 10.2 + est {vram:.1f}) but limit is {VRAM:.1f}"
            if gpu
            else None,
        )
    add_task(db, now, "data", "nightly-report", "failed", (1, 2, 0), "you", last_error_code="tq.run.nonzero")
    failed = logs / "nightly-report.log"
    failed.write_text("reading sales\nKeyError: 'price' in report.py, line 88\n", encoding="utf-8")
    rid = add_run(
        db,
        project="data",
        task_id="nightly-report",
        started_at=iso(now - 5 * HOUR),
        finished_at=iso(now - 5 * HOUR + 4 * MIN),
        status="failed",
        exit_code=1,
        wall_sec=240,
        last_error_code="tq.run.nonzero",
        last_log_line="KeyError: 'price' in report.py, line 88",
        log_path=str(failed),
    )
    db.execute("UPDATE tasks SET last_run_id = ? WHERE task_id = 'nightly-report'", (rid,))
    db.execute(
        "UPDATE tasks SET last_run_id = (SELECT MAX(run_id) FROM runs r WHERE r.project = tasks.project "
        "AND r.task_id = tasks.task_id) WHERE last_run_id IS NULL"
    )
    db.execute(
        "INSERT INTO project_steer (project, level, set_by, set_at) VALUES ('web-shop','first','you',?), "
        "('video','throttle','you',?), ('data','idle','you',?)",
        (now - 900, now - 900, now - 900),
    )
    for key, value in {
        "max_running_tasks": "4",
        "ram_limit_pct": "88",
        "ram_hard_limit_pct": "95",
        "gpu_vram_limit_gib": "12",
        "cpu_limit_pct": "100",
    }.items():
        db.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, value))
    db.commit()
    return ids


def afternoon(now: float) -> str:
    """A time zone in which it is about 16:00 now, so the pictures look the same whenever they are made."""
    shift = (16 - datetime.fromtimestamp(now, UTC).hour + 11) % 24 - 11
    return f"Etc/GMT{-shift:+d}" if shift else "Etc/UTC"


def hash_of(text: str) -> int:
    return int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)


def spread_usage(db: sqlite3.Connection, project: str, start: float, dur: float, cores: float, gpu: float, vram: float):
    """What the daemon would have measured: one row per started hour."""
    end = start + dur
    while start < end:
        stop = min(end, (math.floor(start / HOUR) + 1) * HOUR)
        s = stop - start
        db.execute(
            "INSERT INTO usage_snapshot (ts, project, operator, cpu_seconds, gpu_seconds, gpu_busy_seconds, run_seconds, "
            "gpu_run_seconds) VALUES (?,?,'',?,?,?,?,?) ON CONFLICT DO UPDATE SET cpu_seconds = cpu_seconds + "
            "excluded.cpu_seconds, gpu_seconds = gpu_seconds + excluded.gpu_seconds, gpu_busy_seconds = gpu_busy_seconds "
            "+ excluded.gpu_busy_seconds, run_seconds = run_seconds + excluded.run_seconds, gpu_run_seconds = "
            "gpu_run_seconds + excluded.gpu_run_seconds",
            (int(stop) - 1, project, s * cores, s * vram, s * gpu, s, s if vram else 0),
        )
        start = stop


def ready(pg: Any) -> None:
    pg.get_by_text("Loading...").first.wait_for(state="hidden")
    pg.wait_for_timeout(1500)


def save_png(raw: bytes, name: str) -> None:
    from PIL import Image

    im = Image.open(io.BytesIO(raw)).convert("RGB")
    if im.width > 1600:
        im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
    im = im.quantize(192, dither=0)
    SCREENS.mkdir(parents=True, exist_ok=True)
    im.save(SCREENS / f"{name}.png", optimize=True)
    print(f"{name}.png {im.size[0]}x{im.size[1]}, {(SCREENS / f'{name}.png').stat().st_size // 1024} KB", flush=True)


def social_card(pg: Any) -> None:
    from PIL import Image

    icon = base64.b64encode((ASSETS / "icon.png").read_bytes()).decode()
    pg.set_viewport_size({"width": 1200, "height": 630})
    pg.set_content(CARDS.read_text(encoding="utf-8").replace("ICON", icon))
    pg.wait_for_timeout(500)
    im = Image.open(io.BytesIO(pg.screenshot())).convert("RGB").resize((1200, 630), Image.LANCZOS)
    im.save(ASSETS / "social.jpg", quality=90, optimize=True)


def tour(pg: Any, url: str, db: sqlite3.Connection, ids: dict[str, int]) -> None:
    """The moving picture: bars advance, then why, timeline, chart, steering, and the finished test run."""
    from PIL import Image

    frames: list[tuple[Any, int]] = []

    def frame(ms: int) -> None:
        im = Image.open(io.BytesIO(pg.screenshot())).convert("RGB").resize((1080, 675), Image.LANCZOS)
        frames.append((im, ms))

    def show(page: str, ms: int) -> None:
        pg.goto(f"{url}/?page={page}")
        ready(pg)
        frame(ms)

    pg.set_viewport_size({"width": 1440, "height": 900})
    for step, ms in enumerate((1500, 700, 700, 700, 1200)):
        for name, first, plus in (("build-release", 62, 2), ("train-small", 38, 1), ("test-suite", 81, 4)):
            db.execute("UPDATE runs SET progress_pct = ? WHERE run_id = ?", (first + plus * step, ids[name]))
        db.commit()
        show("queue", ms)
    open_task(pg, "render-intro")
    frame(900)
    pg.get_by_role("button", name="Why not running?").click()
    pg.wait_for_timeout(1000)
    frame(3000)
    show("timeline", 400)
    pg.locator("#tl-hours").select_option("6")
    pg.wait_for_timeout(1500)
    frame(2800)
    show("queue", 300)
    open_chart(pg)
    frame(3000)
    show("steering", 2800)
    done = iso(time.time())
    db.execute(
        "UPDATE runs SET status = 'completed', progress_pct = 100, exit_code = 0, finished_at = ? WHERE run_id = ?",
        (done, ids["test-suite"]),
    )
    db.execute("UPDATE tasks SET status = 'completed', updated_at = ? WHERE task_id = 'test-suite'", (done,))
    db.commit()
    show("queue", 300)
    pg.wait_for_timeout(4000)  # the sidebar follows the live stream
    frame(2500)
    q = [f.quantize(96, dither=0) for f, _ in frames]
    gif = ASSETS / "demo.gif"
    q[0].save(gif, save_all=True, append_images=q[1:], duration=[d for _, d in frames], loop=0, optimize=True)
    print(f"demo.gif {len(q)} frames, {gif.stat().st_size // 1024} KB", flush=True)


def open_task(pg: Any, name: str) -> None:
    pg.locator("#queue-tbody tr", has_text=name).first.locator(".task-cell .task-id-mono").click()
    pg.locator("#tq-drawer").wait_for(state="visible")
    pg.wait_for_timeout(1200)


def open_chart(pg: Any) -> None:
    open_task(pg, "test-suite")
    pg.locator("#tq-drawer .tq-metric-row", has_text="tests_passed").locator(".tq-spark-btn").click()
    pg.wait_for_timeout(2500)
    pg.mouse.move(5, 5)


def close_up(pg: Any, selector: str, name: str, pad: int = 0) -> None:
    """One part of the page: a whole page is unreadable at half width."""
    box = pg.locator(selector).first.bounding_box()
    size = pg.viewport_size
    x, y = max(0, box["x"] - pad), max(0, box["y"] - pad)
    w, h = min(box["width"] + 2 * pad, size["width"] - x), min(box["height"] + 2 * pad, size["height"] - y)
    save_png(pg.screenshot(clip={"x": x, "y": y, "width": w, "height": h}), name)


def shoot(pg: Any, url: str, only: list[str]) -> None:
    def want(name: str) -> bool:
        return not only or name in only

    def open_page(page: str, width: int = 1440, height: int = 900) -> None:
        pg.set_viewport_size({"width": width, "height": height})
        pg.goto(f"{url}/?page={page}")
        ready(pg)

    if want("queue"):
        open_page("queue")
        save_png(pg.screenshot(), "queue")
    if want("why"):
        open_page("queue")
        open_task(pg, "render-intro")
        pg.get_by_role("button", name="Why not running?").click()
        pg.wait_for_timeout(1500)
        close_up(pg, "[role=dialog]:visible:has-text('Why:')", "why")
    if want("timeline"):
        open_page("timeline", 1180, 680)
        pg.locator("#tl-hours").select_option("6")
        pg.wait_for_timeout(1500)
        close_up(pg, "#timeline .card", "timeline", 16)
    if want("metrics"):
        open_page("queue")
        open_chart(pg)
        close_up(pg, "dialog[open]", "metrics")
    if want("usage"):
        open_page("usage")
        save_png(pg.screenshot(), "usage")
    if want("steering"):
        open_page("steering", 1360, 680)
        close_up(pg, "#steering", "steering")


def record(only: list[str]) -> None:
    from playwright.sync_api import sync_playwright

    tmp = Path(tempfile.mkdtemp(prefix="tq-screens-"))
    os.environ["TQDAEMON_HOME"] = str(tmp)  # nothing here may reach the live home
    os.environ["TQ_NO_NVML"] = "1"
    from tqdaemon import resources
    from tqdaemon.config import load_projects
    from tqdaemon.db import open_db
    from tqdaemon.web import make_handler
    from tqdaemon.web.responses import BoundedThreadingHTTPServer

    try:
        with ExitStack() as stack:
            invented_computer(stack)
            db = open_db(tmp / "queue.db")
            stack.callback(db.close)
            now = time.time()
            db.execute(
                "INSERT OR REPLACE INTO master_lease (singleton, holder, expires_at) VALUES (1, 'workstation', ?)",
                (int(now) + DAY,),
            )
            ids = seed(db, tmp, now)
            yaml = "".join(f"  {p}:\n    root: {tmp.as_posix()}/{p}\n" for p in ("web-shop", "ml-lab", "video", "data"))
            (tmp / "projects.yaml").write_text(f"projects:\n{yaml}", encoding="utf-8")
            projects = load_projects(tmp)
            system = resources.detect_system()
            handler = make_handler(db, {}, system, lambda: projects, tmp / "queue.db", "127.0.0.1")
            server = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.server_close)
            stack.callback(server.shutdown)
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                ctx = browser.new_context(
                    service_workers="block",
                    device_scale_factor=2,
                    color_scheme="dark",
                    timezone_id=afternoon(now),
                )
                pg = ctx.new_page()
                pg.set_default_timeout(15_000)
                bad: list[str] = []
                pg.on("response", lambda r: r.status >= 400 and bad.append(f"{r.status} {r.url}"))
                pg.on("pageerror", lambda e: bad.append(f"page error: {e}"))
                stack.callback(lambda: bad and print("problems while recording:", *sorted(set(bad)), sep="\n  "))
                url = f"http://127.0.0.1:{server.server_address[1]}"
                shoot(pg, url, only)
                if not only or "social" in only:
                    social_card(ctx.new_page())
                if not only or "gif" in only:
                    tour(pg, url, db, ids)
                browser.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="record even when nothing changed")
    ap.add_argument("--check", action="store_true", help="exit 1 when the pictures are out of date; record nothing")
    ap.add_argument("--only", nargs="+", default=[], metavar="NAME", help="only these pictures, for example: queue why")
    args = ap.parse_args()
    want = inputs_hash()
    current = STAMP.is_file() and STAMP.read_text().strip() == want
    if args.check or (current and not args.force):
        print("pictures are current" if current else "pictures are OUT OF DATE")
        return 0 if current else 1
    record(args.only)
    (SITE / "screens").mkdir(exist_ok=True)
    for src in [ASSETS / "social.jpg", ASSETS / "demo.gif", *SCREENS.glob("*.png")]:
        shutil.copyfile(src, SITE / src.relative_to(ASSETS))
    if not args.only:
        STAMP.write_text(want + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
