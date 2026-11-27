import base64
import json
import logging
import os
import platform
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import psutil

from tqdaemon import __version__ as _WORKER_VERSION
from tqdaemon.config import (
    MAX_SUPPORTED_PROTOCOL,
    MIN_SUPPORTED_PROTOCOL,
    PROTOCOL_VERSION,
    WORK_LONGPOLL_MAX_SEC,
    load_projects,
)
from tqdaemon.db import SCHEMA_VERSION as _WORKER_SCHEMA
from tqdaemon.reap import terminate_tree

# F-208: HTTP + auth live in worker_http (re-exported for existing imports).
from tqdaemon.worker_http import (
    _auth_headers,
    set_auth_token,
)
from tqdaemon.worker_http import (
    auth_token as _auth_token_get,
)
from tqdaemon.worker_http import (
    get_json as _get,
)
from tqdaemon.worker_http import (
    post_json as _post,
)

# F-208: outbox helpers live in worker_outbox (re-exported for existing imports).
from tqdaemon.worker_outbox import (
    pending_finalize_dir,
    pending_finalize_is_ack,
    pending_finalize_is_permanent_reject,
    quarantine_pending_finalize,
    write_pending_finalize,
)

_log = logging.getLogger(__name__)


def post_finalize(
    master_url: str,
    payload: dict,
    *,
    post_fn=None,
) -> dict | None:
    fn = post_fn or _post
    return fn(f"{master_url.rstrip('/')}/api/worker/finalize", payload)


_flush_pending_last_err: float = 0.0  # monotonic time of last logged delivery failure


def flush_pending_finalize(
    home: Path,
    master_url: str,
    *,
    post_fn=None,
) -> int:
    """Deliver leftover pending-finalize files. Returns how many remain.

    E8: only log delivery failures once per 60s to avoid spamming stderr when
    the master is transiently down and the daemon retries every tick.
    """
    global _flush_pending_last_err
    d = pending_finalize_dir(home)
    if not d.is_dir():
        return 0
    remaining = 0
    failed_count = 0
    for p in sorted(d.glob("*.json")):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            remaining += 1
            continue
        resp = post_finalize(master_url, payload, post_fn=post_fn)
        if pending_finalize_is_ack(resp):
            p.unlink(missing_ok=True)
            _flush_pending_last_err = 0.0  # reset on success
        elif pending_finalize_is_permanent_reject(resp):
            quarantine_pending_finalize(home, p, str((resp or {}).get("error") or "rejected"))
            print(
                f"[worker] quarantined pending finalize {p.name}: {(resp or {}).get('error')}",
                file=sys.stderr,
            )
        else:
            remaining += 1
            failed_count += 1
    if failed_count:
        now = time.monotonic()
        if now - _flush_pending_last_err >= 60.0:
            print(
                f"[worker] flush_pending_finalize: {failed_count} file(s) not acked (master unreachable?)",
                file=sys.stderr,
            )
            _flush_pending_last_err = now
    return remaining


def finalize_run(
    home: Path,
    master_url: str,
    run_id: int,
    worker_id: str,
    token: str | None = None,
    *,
    extra: dict | None = None,
    attempts: int = 5,
    post_fn=None,
    sleep_fn=None,
) -> bool:
    """F-056: write outbox, retry POST while `_post` returns None/non-ack.

    Returns True if the master acked (or the attempt is gone). On False the
    pending file remains for `flush_pending_finalize` after reconnect/restart.
    """
    payload: dict = {"run_id": run_id, "worker_id": worker_id, **(extra or {})}
    if token:
        payload["finalize_token"] = token
    write_pending_finalize(home, payload)
    sleeper = sleep_fn or time.sleep
    delay = 1.0
    for i in range(attempts):
        resp = post_finalize(master_url, payload, post_fn=post_fn)
        if pending_finalize_is_ack(resp):
            (pending_finalize_dir(home) / f"{run_id}.json").unlink(missing_ok=True)
            return True
        if i < attempts - 1:
            sleeper(delay)
            delay = min(delay * 2, 8.0)
    print(
        f"[worker] finalize not acked after {attempts} attempts; pending {run_id} kept",
        file=sys.stderr,
    )
    return False


def get_sys_info() -> dict:

    from tqdaemon.resources import _detect_gpus

    ram = psutil.virtual_memory().total / (1024**3)
    cores = psutil.cpu_count(logical=True) or 1

    gpus = _detect_gpus()

    # B4 / F-212: enrich GPUs; keep driver_version and cuda_version distinct.
    # nvidia-smi cuda_version is the max CUDA the *driver* supports (not toolkit).
    driver_version = ""
    cuda_version = ""
    try:
        _result = subprocess.run(
            [  # noqa: S607
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,compute_cap,driver_version,cuda_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if _result.returncode == 0:
            gpu_details = []
            for _line in _result.stdout.strip().split("\n"):
                if not _line.strip():
                    continue
                _parts = [p.strip() for p in _line.split(",")]
                if len(_parts) >= 5:
                    entry = {
                        "name": _parts[0],
                        "vram_gib": round(float(_parts[1]) / 1024, 2),
                        "vram_free_gib": round(float(_parts[2]) / 1024, 2),
                        "compute_cap": _parts[3],
                        "driver_version": _parts[4],
                    }
                    if len(_parts) >= 6 and _parts[5]:
                        entry["cuda_version"] = _parts[5]
                    gpu_details.append(entry)
            if gpu_details:
                gpus = gpu_details
                driver_version = str(gpus[0].get("driver_version") or "")
                cuda_version = str(gpus[0].get("cuda_version") or "")
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass

    vram = round(sum(g.get("vram_gib", 0.0) for g in gpus), 1)
    python_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"

    import os as _os

    return {
        "os": platform.system().lower(),
        "arch": platform.machine().lower(),
        "ram_gib": round(ram, 1),
        "cpu_cores": cores,
        "gpu_vram_gib": vram,
        # Per-device inventory so the master can first-fit against a single
        # card instead of the pooled total (a 2x12GiB worker != one 24GiB GPU).
        "gpus": gpus,
        "python_version": python_version,
        # Max CUDA version the NVIDIA driver advertises (nvidia-smi cuda_version).
        "cuda_version": cuda_version,
        "driver_version": driver_version,
        "stable": _os.environ.get("TQ_WORKER_STABLE", "0") == "1",
    }


_GPU_FREE_TTL_SEC = 15.0
_gpu_free_cache: dict = {"at": -1e9, "val": []}


def _nvidia_smi_free_cached() -> list[dict]:
    now = time.monotonic()
    if now - _gpu_free_cache.get("at", -1e9) < _GPU_FREE_TTL_SEC:  # .get: the cache registry may clear it
        return list(_gpu_free_cache.get("val", []))
    out: list[dict] = []
    try:
        _r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        if _r.returncode == 0:
            for _line in _r.stdout.strip().split("\n"):
                _line = _line.strip()
                if _line:
                    try:
                        out.append({"vram_free_gib": round(float(_line) / 1024, 2)})
                    except ValueError:
                        pass
    except (OSError, subprocess.SubprocessError):
        pass
    _gpu_free_cache.update(at=now, val=out)
    return list(out)


def get_live_load() -> dict:
    """R-008: host live load for worker heartbeat (leftover capacity on the master)."""
    ram = psutil.virtual_memory()
    cores = psutil.cpu_count(logical=True) or 1
    vram_used = 0.0
    vram_total = 0.0
    gpu_free_list: list[dict] = []
    try:
        from tqdaemon.resources import _detect_gpus

        gpus = _detect_gpus()
        vram_total = round(sum(float(g.get("vram_gib", 0.0)) for g in gpus), 2)
        vram_used = round(sum(float(g.get("vram_used_gib", 0.0)) for g in gpus), 2)
    except Exception:  # noqa: BLE001 - hardware probes (NVML, nvidia-smi) fail in many ways
        gpus = []
    # B4: per-device free VRAM. The probe above already reports total and used per device, so
    # derive free from it; spawn nvidia-smi only when it lacks those fields (it ran every heartbeat,
    # slow on Windows), and then at most every _GPU_FREE_TTL_SEC.
    if gpus and all("vram_gib" in g and "vram_used_gib" in g for g in gpus):
        gpu_free_list = [
            {"vram_free_gib": round(max(0.0, float(g["vram_gib"]) - float(g["vram_used_gib"])), 2)} for g in gpus
        ]
    else:
        gpu_free_list = _nvidia_smi_free_cached()
    try:
        cpu_used = sum(psutil.cpu_percent(percpu=True)) / 100.0
    except (OSError, psutil.Error):
        cpu_used = 0.0
    result: dict = {
        "ram_used_gib": round(ram.used / (1024**3), 2),
        "ram_total_gib": round(ram.total / (1024**3), 2),
        "vram_used_gib": vram_used,
        "vram_total_gib": vram_total,
        "cpu_used": round(cpu_used, 2),
        "cpu_total_cores": cores,
    }
    if gpu_free_list:
        result["gpu_free"] = gpu_free_list
    return result


def safe_upgrade_url(master_url: str, upgrade_url: str) -> str | None:
    """S8: the wheel must come from the master itself.

    Plain concatenation let ``upgrade_url="@evil.example/x"`` turn ``http://master`` into
    ``http://master@evil.example/x`` (the worker's auth headers then go to evil.example).
    """
    u = (upgrade_url or "").strip()
    if not u.startswith("/") or u.startswith("//") or "\\" in u or "@" in u.split("?")[0] or "://" in u:
        return None
    return master_url.rstrip("/") + u


def _check_worker_upgrade(
    master_url: str,
    home: Path,
    *,
    pin_version: bool = False,
    active_run: bool = False,
) -> bool:
    """W7.5: Check if master has a newer wheel and self-upgrade if so.

    Returns True if an upgrade was applied (process re-execs and never returns).
    Returns False if nothing to do or skipped.
    pin_version=True or active_run=True suppresses the upgrade.
    """
    import hashlib
    import shutil

    if pin_version:
        return False

    info = _get(f"{master_url}/api/worker/version")
    if not info or not info.get("upgrade_url") or not info.get("sha256"):
        return False

    master_ver = info.get("version", "")
    master_sha = info.get("sha256", "")
    # S6: with a shared token, only upgrade to a wheel the master signed with it.
    from tqdaemon.worker_http import auth_token as _worker_token

    _tok = _worker_token()
    if _tok:
        from tqdaemon.auth import verify_upgrade

        if not verify_upgrade(_tok, str(master_ver), str(master_sha), info.get("sig")):
            print("[worker] Upgrade refused: master did not sign the wheel with the shared token", file=sys.stderr)
            return False
    try:
        mv = tuple(int(x) for x in master_ver.split(".")[:3])
        wv = tuple(int(x) for x in _WORKER_VERSION.split(".")[:3])
    except (AttributeError, ValueError):
        return False

    if mv <= wv:
        return False  # worker is current

    if active_run:
        print(
            f"[worker] Upgrade available ({_WORKER_VERSION} → {master_ver}), "
            "will upgrade after current task completes.",
            file=sys.stderr,
        )
        return False

    print(f"[worker] Auto-upgrade: {_WORKER_VERSION} → {master_ver}", file=sys.stderr)

    # Download wheel streaming to disk (avoid holding 10–50 MB in RAM).
    wheel_url = safe_upgrade_url(master_url, str(info["upgrade_url"]))
    if wheel_url is None:
        print("[worker] Upgrade refused: upgrade_url is not a plain path on the master", file=sys.stderr)
        return False
    req = urllib.request.Request(wheel_url, headers=_auth_headers(), method="GET")  # noqa: S310
    wheels_dir = home / "wheels"
    wheels_dir.mkdir(parents=True, exist_ok=True)
    prev_wheel = wheels_dir / "worker_prev.whl"
    new_wheel = wheels_dir / "worker_new.whl"
    try:
        h = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=120) as resp, open(new_wheel, "wb") as out:  # noqa: S310
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                h.update(chunk)
                out.write(chunk)
        actual_sha = h.hexdigest()
    except Exception as e:  # noqa: BLE001 - any download error aborts the upgrade
        print(f"[worker] Upgrade download failed: {e}", file=sys.stderr)
        new_wheel.unlink(missing_ok=True)
        return False

    # Verify SHA-256.
    if actual_sha != master_sha:
        print(
            f"[worker] Upgrade aborted: SHA-256 mismatch (got {actual_sha[:16]}…, expected {master_sha[:16]}…)",
            file=sys.stderr,
        )
        new_wheel.unlink(missing_ok=True)
        return False

    # Backup current wheel for rollback.
    cur_wheel = wheels_dir / "worker.whl"
    if cur_wheel.is_file():
        shutil.copy2(cur_wheel, prev_wheel)
    new_wheel.replace(cur_wheel)

    # Install into the running Python environment.
    install_ok = False
    for installer in (
        [sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-deps", str(cur_wheel)],
        ["uv", "pip", "install", "--reinstall", str(cur_wheel)],
    ):
        try:
            result = subprocess.run(installer, capture_output=True, text=True, timeout=120)  # noqa: S603
            if result.returncode == 0:
                install_ok = True
                break
            print(f"[worker] installer {installer[0]} failed: {result.stderr.strip()}", file=sys.stderr)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[worker] installer error: {e}", file=sys.stderr)

    if not install_ok:
        # Rollback: restore previous wheel.
        if prev_wheel.is_file():
            print("[worker] Upgrade failed — rolling back to previous wheel.", file=sys.stderr)
            for installer in (
                [sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-deps", str(prev_wheel)],
                ["uv", "pip", "install", "--reinstall", str(prev_wheel)],
            ):
                try:
                    r = subprocess.run(installer, capture_output=True, text=True, timeout=120)  # noqa: S603
                    if r.returncode == 0:
                        break
                except (OSError, subprocess.SubprocessError):
                    pass
        return False

    print(f"[worker] Upgrade to {master_ver} successful — restarting.", file=sys.stderr)
    _restart_process()
    return True  # only reached when _restart_process is replaced (tests)


def _restart_process() -> None:
    """Re-exec the worker on the freshly installed wheel (separate so tests can replace it)."""
    try:
        os.execv(sys.executable, [sys.executable] + sys.argv)  # noqa: S606 - re-exec of this interpreter after a verified upgrade
    except OSError as exc:
        print(f"[worker] FATAL: execv failed after upgrade: {exc} — exiting.", file=sys.stderr)
        sys.exit(1)
    # os.execv replaces the process image; if it returns, treat as fatal.
    sys.exit(1)


def _load_worker_conf(home: Path) -> tuple[bool, str | None]:
    """(pin_worker_version, per-worker token) from home/worker.yaml (W7.5, C1)."""
    conf_p = home / "worker.yaml"
    if conf_p.is_file():
        try:
            import yaml as _yaml

            _wconf = _yaml.safe_load(conf_p.read_text(encoding="utf-8")) or {}
            return bool(_wconf.get("pin_worker_version", False)), (
                str(_wconf.get("worker_token") or "").strip() or None
            )
        except (ImportError, OSError, ValueError, AttributeError, _yaml.YAMLError):
            pass
    return False, None


def _registration_info(worker_id: str, worker_token: str | None) -> tuple[dict, str]:
    """Registration payload and a fresh session id. C1: credential hash; C3: per-process instance id."""
    import hashlib as _hashlib
    import socket as _socket

    sys_info = get_sys_info()
    sys_info["worker_id"] = worker_id
    sys_info["tags"] = []
    sys_info["protocol"] = PROTOCOL_VERSION
    session_id = str(uuid.uuid4())
    sys_info["session_id"] = session_id
    if worker_token:
        sys_info["credential_hash"] = _hashlib.sha256(worker_token.encode()).hexdigest()
    sys_info["worker_instance_id"] = f"{_socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    return sys_info, session_id


def _recover_journal(home: Path, worker_id: str) -> None:
    """After a crash/restart: queue a finalize for every run the journal shows unfinished."""
    from tqdaemon.worker_journal import gc_journal, read_journal, scan_unfinished

    _unfinished = scan_unfinished(home)
    if _unfinished:
        print(f"[worker] Journal recovery: {len(_unfinished)} unfinished run(s)", file=sys.stderr)
        for _run_id, _state in _unfinished:
            _entries = read_journal(home, _run_id)
            if _state == "replay_finalize":
                _exit_e = next((e for e in _entries if e.get("t") == "exit"), {})
                _exit_code = _exit_e.get("code", -1)
                print(f"[worker] Journal: replaying finalize run {_run_id} exit={_exit_code}", file=sys.stderr)
                _pf_path = pending_finalize_dir(home) / f"{_run_id}.json"
                if not _pf_path.is_file():
                    write_pending_finalize(
                        home,
                        {
                            "run_id": _run_id,
                            "worker_id": worker_id,
                            "session_id": str(uuid.uuid4()),
                            "status": _journal_exit_status(_exit_code),
                            "exit_code": _exit_code,
                        },
                    )
                gc_journal(home, _run_id)
            else:
                print(f"[worker] Journal: run {_run_id} has no exit (crashed mid-run)", file=sys.stderr)
                _pf_path = pending_finalize_dir(home) / f"{_run_id}.json"
                if not _pf_path.is_file():
                    # F-194: master FINALIZE_STATUSES rejects "unknown" → permanent
                    # outbox wedge. Use interrupted (accepted + retriable).
                    write_pending_finalize(
                        home,
                        {
                            "run_id": _run_id,
                            "worker_id": worker_id,
                            "session_id": str(uuid.uuid4()),
                            "status": "interrupted",
                            "exit_code": -1,
                        },
                    )


def run_worker(
    home: Path,
    master_url: str,
    worker_id: str,
    *,
    auth_token: str | None = None,
) -> None:
    """Register with the master, then claim and run tasks until drained (see ``Worker``)."""
    Worker(home, master_url, worker_id, auth_token=auth_token).run()


class Worker:
    """One worker process: slot bookkeeping, heartbeat and command threads, and the claim loop."""

    def __init__(self, home: Path, master_url: str, worker_id: str, *, auth_token: str | None = None) -> None:
        self.home = home
        self.master_url = master_url.rstrip("/")
        self.worker_id = worker_id
        self.pin_version, worker_token = _load_worker_conf(home)
        # F-206: CLI --token / TQ_AUTH_TOKEN beat worker.yaml (docs already claim this).
        set_auth_token(auth_token or worker_token or None)
        self.sys_info, self.session_id = _registration_info(worker_id, worker_token)
        self.instance_id = self.sys_info["worker_instance_id"]
        self.slots_lock = threading.Lock()
        self.slots: dict[int, dict] = {}
        self.draining = False
        self._log_seqs: dict[int, int] = {}
        self._finalize_fail_streak = 0
        self._last_register = 0.0
        self._h_thread: threading.Thread | None = None
        self._c_thread: threading.Thread | None = None

        from tqdaemon.worker_slot import WorkerSlot

        self.slot_runner = WorkerSlot(
            home=home,
            master_url=self.master_url,
            worker_id=worker_id,
            session_id=self.session_id,
            finalize_fn=self.finalize,
            log_chunk_fn=self.log_chunk,
            slots_lock=self.slots_lock,
            slots=self.slots,
        )

    # -- slots ---------------------------------------------------------------------------------------
    def slot_count(self) -> int:
        with self.slots_lock:
            return len(self.slots)

    def slot_run_ids(self) -> list[int]:
        with self.slots_lock:
            return list(self.slots)

    @staticmethod
    def _stop_slot(sl: dict) -> None:
        """Flag a slot to stop and write the cooperative-suspend control file."""
        sl["stop_flag"][0] = True
        ctrl = sl["control_file"][0]
        if ctrl is not None:
            try:
                ctrl.parent.mkdir(parents=True, exist_ok=True)
                ctrl.write_text(json.dumps({"action": "suspend"}), encoding="utf-8")
            except OSError:
                pass

    def apply_stop(self, run_ids, kill_ids=()) -> None:
        """Stop the slots for the given run ids (ignores malformed ids and unknown runs).

        ``kill_ids``: operator hard stop — the slot's monitor kills the tree without grace."""
        kills = set()
        for rid in kill_ids or ():
            try:
                kills.add(int(rid))
            except (TypeError, ValueError):
                continue
        for rid in run_ids:
            try:
                irid = int(rid)
            except (TypeError, ValueError):
                continue
            with self.slots_lock:
                sl = self.slots.get(irid)
            if sl is not None:
                if irid in kills:
                    sl.setdefault("kill_flag", [False])[0] = True
                self._stop_slot(sl)

    def _add_slot(self, task: dict) -> None:
        run_id = int(task["run_id"])
        slot = _new_slot(task.get("lease_ttl_sec"))
        with self.slots_lock:
            self.slots[run_id] = slot
        self.slot_runner.start(task, slot, run_id)

    # -- callbacks used by the slot threads ------------------------------------------------------------
    def finalize(self, run_id: int, token: "str | None" = None, **extra: object) -> None:
        # F-056: `_post` returns None on failure — must check the result, not
        # exceptions. Persist the payload first so a restart can flush it.
        extra_payload = dict(extra)
        extra_payload.setdefault("session_id", self.session_id)
        self._log_seqs.pop(run_id, None)  # F-402: one entry per run must not live for the worker's lifetime
        finalize_run(self.home, self.master_url, run_id, self.worker_id, token=token, extra=extra_payload)

    def log_chunk(self, run_id: int, text: str) -> None:
        # Seeded from the clock so a restarted worker never reuses a seq the
        # master already accepted for this run.
        seq = self._log_seqs.get(run_id, int(time.time() * 1000)) + 1
        self._log_seqs[run_id] = seq
        payload = {
            "run_id": run_id,
            "worker_id": self.worker_id,
            "session_id": self.session_id,
            "seq": seq,
            "chunk_b64": base64.b64encode(text.encode("utf-8")).decode(),
        }
        resp = None
        # F-206: bounded retry — seq is idempotent on the master.
        for _attempt in range(3):
            resp = _post(f"{self.master_url}/api/worker/log-chunk", payload)
            if resp is not None:
                break
            time.sleep(0.5 * (2**_attempt))
        # ds2 §1.7: honor stop piggybacked on log-chunk (not only heartbeat).
        stop_ids = resp.get("stop_run_ids") if resp else None
        if stop_ids:
            self.apply_stop(stop_ids, resp.get("kill_run_ids") or ())

    # -- heartbeat thread ------------------------------------------------------------------------------
    def heartbeat_loop(self) -> None:
        while True:
            try:
                self.heartbeat_once()
            except Exception as _e:  # noqa: BLE001 - heartbeat thread guard keeps the loop alive
                print(f"[worker] heartbeat_loop error: {_e}", file=sys.stderr)
                time.sleep(5)

    def heartbeat_once(self) -> None:
        payload: dict = {
            "worker_id": self.worker_id,
            "session_id": self.session_id,
            "worker_instance_id": self.instance_id,
            "protocol": PROTOCOL_VERSION,
            "version": _WORKER_VERSION,
            "schema": _WORKER_SCHEMA,
            "load": get_live_load(),
        }
        run_ids = self.slot_run_ids()
        if run_ids:
            payload["run_ids"] = run_ids
        resp = _post(f"{self.master_url}/api/worker/heartbeat", payload)
        if resp and resp.get("drain_and_stop"):
            print(
                f"[worker] master requested drain-and-stop (version mismatch): {resp.get('reason', '')}",
                file=sys.stderr,
            )
            # F-039: drain = finish running tasks, claim nothing new, then exit (main loop).
            self.draining = True
        stop_ids = resp.get("stop_run_ids") if resp else None
        if stop_ids:
            self.apply_stop(stop_ids, resp.get("kill_run_ids") or ())
        # (F-402: the legacy stop-all branch is gone - the master always sends stop_run_ids with it.)
        if resp and resp.get("sync_requested"):
            # F-206: defer git/uv sync while tasks are running (code under feet).
            if self.slot_count() > 0:
                print("[worker] sync deferred until idle (tasks running)", file=sys.stderr)
            else:
                _spawn_sync("sync", self.home, self.master_url)
        if resp and resp.get("file_sync_requested") and self.slot_count() == 0:
            _spawn_sync("file_sync", self.home, self.master_url)
        hb_ok = bool(resp and resp.get("ok"))
        if hb_ok:
            self._extend_leases(resp.get("lease_ttl_sec"))
        self._fence_slots(hb_ok)
        from tqdaemon.config import WORKER_HEARTBEAT_SEC

        time.sleep(WORKER_HEARTBEAT_SEC)

    def _extend_leases(self, ttl: object) -> None:
        if ttl is None:
            return
        try:
            exp = time.monotonic() + float(ttl)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return
        with self.slots_lock:
            for sl in self.slots.values():
                sl.setdefault("lease_expires_at", [None])[0] = exp

    def _fence_slots(self, hb_ok: bool) -> None:
        """R-012: if heartbeats fail, stop children before the master reclaims the lease.

        Compares local monotonic times only, so an NTP step / VM resume cannot fire it."""
        from tqdaemon.fencing import should_stop_for_lost_lease

        now = time.monotonic()
        with self.slots_lock:
            for sl in list(self.slots.values()):
                if sl.get("fenced"):
                    continue  # the fence already terminated it: do not re-terminate and re-log every heartbeat
                # (A cooperative stop also sets stop_flag; a child that ignores it must still be fenced, or the master
                # reclaims the lease and the task runs twice.)
                expires = sl.get("lease_expires_at", [None])[0]
                if not should_stop_for_lost_lease(now, expires, heartbeat_ok=hb_ok):
                    # ds2 §1.2: if the first heartbeat never succeeded (expires is None)
                    # and heartbeats keep failing past a grace window, stop the child
                    # before the master reclaims the lease and re-runs the task.
                    if expires is None and not hb_ok:
                        if now - sl.get("created_at", [now])[0] < 90:
                            continue
                    else:
                        continue
                sl["stop_flag"][0] = True
                sl["fenced"] = True
                proc = sl.get("proc", [None])[0]
                if proc is not None:
                    try:
                        terminate_tree(proc, background=True)
                    except Exception:  # noqa: BLE001 - terminate is best-effort
                        _log.debug("terminate_tree failed in lease fence", exc_info=True)
                print("[worker] lease fence: master unreachable; stopping child before lease expiry", file=sys.stderr)

    # -- command thread --------------------------------------------------------------------------------
    def dispatch_command(self, cmd: dict) -> None:
        """G1: dispatch a single command dict received from /api/worker/commands."""
        kind = cmd.get("type")
        if kind == "stop_run_ids":
            self.apply_stop(cmd.get("run_ids") or [], cmd.get("kill_run_ids") or ())
        elif kind == "drain":
            self.draining = True  # F-039: running tasks finish; stopping them is stop_run_ids' job
        elif kind in ("sync", "file_sync") and self.slot_count() > 0:
            # F-392: same rule as the heartbeat path (F-206) - never change code under running tasks.
            print(f"[worker] {kind} command deferred until idle (tasks running)", file=sys.stderr)
        elif kind in ("sync", "file_sync"):
            _spawn_sync(kind, self.home, self.master_url)

    def command_loop(self) -> None:
        """G1: long-poll /api/worker/commands for sub-second command delivery."""
        wait_sec = 25
        while True:
            try:
                t0 = time.monotonic()
                # F-206: client timeout must exceed server wait (was 10 vs 25 → spam).
                resp = _get(
                    f"{self.master_url}/api/worker/commands?worker_id={self.worker_id}"
                    f"&session_id={self.session_id}&wait={wait_sec}",
                    timeout=float(wait_sec + 10),
                )
                if resp and isinstance(resp.get("commands"), list):
                    for cmd in resp["commands"]:
                        self.dispatch_command(cmd)
                    # Fast empty return under long-poll budget starvation: do not hot-spin.
                    if not resp["commands"] and (time.monotonic() - t0) < 1.0:
                        time.sleep(1.0)
                elif resp is None:
                    time.sleep(2)  # master unreachable: do not hot-spin
            except Exception as _e:  # noqa: BLE001 - command thread guard keeps the loop alive
                print(f"[worker] command_loop error: {_e}", file=sys.stderr)
                time.sleep(5)

    def _ensure_threads(self) -> None:
        # W1.7: threads can't be re-started after they die; create new ones.
        if self._h_thread is None or not self._h_thread.is_alive():
            self._h_thread = threading.Thread(target=self.heartbeat_loop, daemon=True)
            self._h_thread.start()
        if self._c_thread is None or not self._c_thread.is_alive():
            self._c_thread = threading.Thread(target=self.command_loop, daemon=True, name="tq-worker-cmd")
            self._c_thread.start()

    # -- main loop -------------------------------------------------------------------------------------
    @staticmethod
    def _check_protocol(master_proto: object) -> None:
        if master_proto is None:
            return
        try:
            mp = int(master_proto)  # type: ignore[call-overload]
        except (TypeError, ValueError):
            return
        if mp < MIN_SUPPORTED_PROTOCOL:
            print(
                f"[worker] FATAL: master protocol v{mp} is too old "
                f"(minimum supported: v{MIN_SUPPORTED_PROTOCOL}). Exiting.",
                file=sys.stderr,
            )
            sys.exit(1)
        if mp > MAX_SUPPORTED_PROTOCOL:
            print(
                f"[worker] WARNING: master protocol v{mp} is newer than "
                f"this worker (max supported: v{MAX_SUPPORTED_PROTOCOL}). "
                "Continuing, but some features may not work.",
                file=sys.stderr,
            )

    def register(self) -> bool:
        """(Re-)register with the master; False means wait and retry."""
        self.sys_info["projects"] = list(load_projects(self.home).keys())
        reg = _post(f"{self.master_url}/api/worker/register", self.sys_info)
        if not (reg and reg.get("ok")):
            err = (reg or {}).get("error") if reg else None
            print(f"[worker] Registration failed{': ' + err if err else ''}, retrying in 10s...", file=sys.stderr)
            return False
        self._check_protocol(reg.get("protocol"))
        # W7.5: check for available upgrade when idle
        if not self.pin_version and self.slot_count() == 0:
            _check_worker_upgrade(self.master_url, self.home, pin_version=self.pin_version, active_run=False)
        self._ensure_threads()
        return True

    def _outbox_blocked(self) -> bool:
        """F-056: do not claim new work until leftover finalizes are acked."""
        if flush_pending_finalize(self.home, self.master_url) <= 0:
            self._finalize_fail_streak = 0
            return False
        self._finalize_fail_streak += 1
        # ds2 §7.5: exponential backoff so a prolonged master outage doesn't spin at 5s.
        backoff = min(5 * (2 ** (self._finalize_fail_streak - 1)), 300)
        print(f"[worker] pending finalize not acked; not claiming new work (retry in {backoff}s)", file=sys.stderr)
        time.sleep(backoff)
        return True

    def claim_once(self) -> None:
        """Long-poll next-task and start a slot for each task the master hands out."""
        wait_sec = max(0, int(WORK_LONGPOLL_MAX_SEC) - 5)
        task_resp = _get(
            f"{self.master_url}/api/worker/next-task?worker_id={self.worker_id}"
            f"&protocol={PROTOCOL_VERSION}&session_id={self.session_id}"
            f"&wait={wait_sec}",
            timeout=float(wait_sec) + 15.0,
        )
        if task_resp and task_resp.get("error") and not task_resp.get("task"):
            print(f"[worker] next-task error: {task_resp['error']}", file=sys.stderr)
            time.sleep(5)
            return
        # H5: batch claiming — server returns {"tasks": [...]} for count > 1.
        if task_resp and isinstance(task_resp.get("tasks"), list):
            for single in task_resp["tasks"]:
                if single.get("task"):
                    self._add_slot(single)
            return
        if not task_resp:
            time.sleep(5)
            return
        if task_resp.get("task"):
            self._add_slot(task_resp)

    def step(self) -> bool:
        """One pass of the main loop; False when the worker should exit."""
        # F-039: drain_and_stop means "finish current tasks then exit".
        if self.draining:
            if self.slot_count() > 0:
                time.sleep(1)
                return True
            print("[worker] drain-and-stop complete — exiting.", file=sys.stderr)
            return False
        now = time.monotonic()
        if now - self._last_register > 60:
            if not self.register():
                time.sleep(10)
                return True
            self._last_register = now
        if self._outbox_blocked():
            return True
        if _SYNC_LOCK.locked():
            # git pull / uv sync in progress: a task claimed now would start on half-updated code.
            time.sleep(1)
            return True
        self.claim_once()
        return True

    def run(self) -> None:
        _recover_journal(self.home, self.worker_id)
        si = self.sys_info
        print(f"[worker] Starting worker '{self.worker_id}' session={self.session_id}...")
        print(
            f"[worker] System Info: OS={si['os']}, Arch={si['arch']}, RAM={si['ram_gib']}G, "
            f"Cores={si['cpu_cores']}, VRAM={si['gpu_vram_gib']}G"
        )
        print(f"[worker] Master Coordinator: {self.master_url}")
        if _auth_token_get():  # F-367: the auth_token parameter shadows the getter
            print("[worker] Auth token: set")
        while self.step():
            pass


def _new_slot(lease_ttl_sec: object = None) -> dict:
    """State of one claimed run (lists so the slot thread and heartbeat share mutations)."""
    slot: dict = {
        "stop_flag": [False],
        "control_file": [None],
        "proc": [None],
        "lease_expires_at": [None],
        "created_at": [time.monotonic()],
    }
    if lease_ttl_sec is not None:
        try:
            slot["lease_expires_at"][0] = time.monotonic() + float(lease_ttl_sec)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            pass
    return slot


def _spawn_sync(kind: str, home: Path, master_url: str) -> None:
    """Start a code (``sync``: git/uv) or allowlisted-file (``file_sync``) pull in the background."""
    if kind == "sync":
        target, args, name = _do_worker_sync, (home,), "tq-worker-sync"
    else:
        target, args, name = _do_worker_file_sync, (home, master_url), "tq-worker-file-sync"
    threading.Thread(target=target, args=args, daemon=True, name=name).start()


def _do_worker_file_sync(home: Path, master_url: str) -> None:
    """Allowlisted file pull from master (tq resync / file_sync_requested)."""
    print("[worker] file_sync_requested: pulling allowlisted project files...")
    try:
        projects = load_projects(home)
    except Exception as e:  # noqa: BLE001 - a bad projects.yaml skips this sync
        print(f"[worker] file-sync: failed to load projects: {e}", file=sys.stderr)
        return
    from tqdaemon.project_sync import pull_from_master

    for name, proj in projects.items():
        root = proj.root if hasattr(proj, "root") else None
        if not root:
            continue
        try:
            result = pull_from_master(
                home=home,
                master_url=master_url,
                project=name,
                project_root=root,
                auth_headers=_auth_headers(),
                force=True,
            )
            if result.get("ok"):
                print(f"[worker] file-sync {name}: fetched={result.get('fetched', 0)} skipped={result.get('skipped')}")
            else:
                print(
                    f"[worker] file-sync {name}: {result.get('error', 'failed')}",
                    file=sys.stderr,
                )
        except Exception as e:  # noqa: BLE001 - one project's sync failure must not stop the others
            print(f"[worker] file-sync {name}: {e}", file=sys.stderr)


_SYNC_LOCK = threading.Lock()


def _journal_exit_status(exit_code: int) -> str:
    """Run status for a journal-replayed exit; same mapping as the live slot (75 = cooperative suspend)."""
    if exit_code == 0:
        return "completed"
    if exit_code == 75:
        return "suspended"
    return "failed"


_SYNC_CMD_TIMEOUT_SEC = 300


def _do_worker_sync(home: Path) -> None:
    """W7.8: git pull + uv sync for every project configured on this worker."""
    if not _SYNC_LOCK.acquire(blocking=False):
        print("[worker] sync already running; ignoring duplicate request")
        return
    try:
        _do_worker_sync_locked(home)
    finally:
        _SYNC_LOCK.release()


def _do_worker_sync_locked(home: Path) -> None:
    print("[worker] sync_requested: updating all projects...")
    try:
        projects = load_projects(home)
    except Exception as e:  # noqa: BLE001 - a bad projects.yaml skips this sync
        print(f"[worker] sync: failed to load projects: {e}", file=sys.stderr)
        return
    for name, proj in projects.items():
        root = proj.root if hasattr(proj, "root") else None
        if not root or not root.is_dir():
            continue
        try:
            from tqdaemon.win_console import hide_console_check_output_kwargs

            _nt = hide_console_check_output_kwargs()
            result = subprocess.run(
                ["git", "pull", "--ff-only"],  # noqa: S607
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=_SYNC_CMD_TIMEOUT_SEC,  # a credential prompt / network hang must not hold _SYNC_LOCK
                **_nt,
            )
            if result.returncode == 0:
                print(f"[worker] sync: {name} git pull OK — {result.stdout.strip() or 'already up to date'}")
            else:
                print(f"[worker] sync: {name} git pull failed: {result.stderr.strip()}", file=sys.stderr)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[worker] sync: {name} git pull error: {e}", file=sys.stderr)
            continue
        if (root / "pyproject.toml").is_file():
            try:
                uv = subprocess.run(
                    ["uv", "sync"],  # noqa: S607
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    timeout=_SYNC_CMD_TIMEOUT_SEC,  # a credential prompt / network hang must not hold _SYNC_LOCK
                    **_nt,
                )
                if uv.returncode == 0:
                    print(f"[worker] sync: {name} uv sync OK")
                else:
                    err = (uv.stderr or uv.stdout or "").strip()
                    print(
                        f"[worker] sync: {name} uv sync failed (rc={uv.returncode}): {err}",
                        file=sys.stderr,
                    )
            except (OSError, subprocess.SubprocessError) as e:
                print(f"[worker] sync: {name} uv sync error: {e}", file=sys.stderr)
    print("[worker] sync complete.")


def install_worker_service(home: Path, worker_id: str) -> None:
    """B4/E5: Install the worker as a platform service."""
    if sys.platform == "win32":
        _install_windows_service(home, worker_id)
    elif sys.platform.startswith("linux"):
        _install_systemd_service(home, worker_id)
    else:
        print(f"[install-service] Platform {sys.platform!r} not yet supported.")


def _install_windows_service(home: Path, worker_id: str) -> None:
    python_exe = sys.executable
    script = f'"{python_exe}" -m tqdaemon.cli worker run --home "{home}" --id "{worker_id}"'
    task_name = f"tq-worker-{worker_id}"
    cmd = ["schtasks", "/create", "/tn", task_name, "/tr", script, "/sc", "onstart", "/ru", "SYSTEM", "/f"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603
        if result.returncode == 0:
            print(f"[install-service] Task Scheduler task {task_name!r} created.")
        else:
            print(f"[install-service] Failed: {result.stderr.strip()}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"[install-service] Error: {e}", file=sys.stderr)


def _install_systemd_service(home: Path, worker_id: str) -> None:
    python_exe = sys.executable
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_name = f"tq-worker-{worker_id}.service"
    unit_path = unit_dir / unit_name
    unit_path.write_text(
        f"[Unit]\nDescription=tqdaemon worker {worker_id}\nAfter=network.target\n\n"
        f"[Service]\nType=simple\n"
        f"ExecStart={python_exe} -m tqdaemon.cli worker run --home {home} --id {worker_id}\n"
        f"Restart=always\nRestartSec=10\nEnvironment=PYTHONUNBUFFERED=1\n\n"
        f"[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    print(f"[install-service] Wrote {unit_path}")
    print(f"[install-service] Enable with: systemctl --user enable --now {unit_name}")


def uninstall_worker_service(home: Path, worker_id: str) -> int:
    if sys.platform == "win32":
        task_name = f"tq-worker-{worker_id}"
        res = subprocess.run(["schtasks", "/delete", "/tn", task_name, "/f"], capture_output=True, text=True)  # noqa: S603, S607
        if res.returncode != 0:
            # e.g. task missing, or created as SYSTEM and this shell is not elevated
            detail = (res.stderr or res.stdout or "").strip()
            print(f"[uninstall-service] Could not remove task {task_name!r}: {detail}", file=sys.stderr)
            return 1
        print(f"[uninstall-service] Removed task {task_name!r}")
    elif sys.platform.startswith("linux"):
        unit_path = Path.home() / ".config" / "systemd" / "user" / f"tq-worker-{worker_id}.service"
        if unit_path.exists():
            unit_path.unlink()
            print(f"[uninstall-service] Removed {unit_path}")
        else:
            print(f"[uninstall-service] Unit not found: {unit_path}")
            return 1
    return 0


def setup_worker(
    home: Path,
    master_url: str,
    worker_id: str | None = None,
    *,
    auth_token: str | None = None,
) -> None:
    set_auth_token(auth_token)
    master_url = master_url.rstrip("/")
    print(f"[setup] Querying project configuration from master: {master_url}...")

    try:
        req = urllib.request.Request(  # noqa: S310
            f"{master_url}/api/worker/projects",
            headers=_auth_headers(),
        )
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            projs = json.loads(resp.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001 - setup reports any fetch error
        print(f"[setup] Failed to fetch project list: {e}", file=sys.stderr)
        return

    if not projs:
        print("[setup] No projects registered on master. Nothing to set up.")
        return

    print(f"[setup] Found {len(projs)} registered projects:")
    for name, p in projs.items():
        print(f"  - {name} (git: {p['git_url'] or 'none'})")

    from tqdaemon.config import registry_path

    reg_p = registry_path(home)
    reg_p.parent.mkdir(parents=True, exist_ok=True)

    existing = {}
    if reg_p.exists():
        import yaml

        try:
            raw = yaml.safe_load(reg_p.read_text(encoding="utf-8")) or {}
            existing = raw.get("projects") or {}
        except (OSError, AttributeError, yaml.YAMLError):
            pass

    new_projects = {}
    for name, p in projs.items():
        git_url = p.get("git_url")
        # F-307: no machine-specific defaults. TQ_WORKER_PROJECTS_ROOT picks the folder for new checkouts;
        # otherwise ~/projects for a standard home and <home>/projects for any other (test or dev) home.
        env_root = (os.environ.get("TQ_WORKER_PROJECTS_ROOT") or "").strip()
        if env_root:
            default_root = Path(env_root) / name
        elif home.name not in (".tqdaemon", ".taskqueue"):
            default_root = home / "projects" / name
        else:
            default_root = Path.home() / "projects" / name

        if name in existing:
            local_root = Path(existing[name].get("root", str(default_root)))
            print(f"[setup] Project '{name}' already configured locally at: {local_root}")
        else:
            local_root = default_root
            print(f"[setup] Setting up project '{name}' at: {local_root}")

        local_root.parent.mkdir(parents=True, exist_ok=True)

        if git_url and not local_root.is_dir():
            print(f"[setup] Cloning '{name}' from {git_url}...")
            try:
                from tqdaemon.win_console import hide_console_check_output_kwargs

                _nt = hide_console_check_output_kwargs()
                subprocess.run(["git", "clone", git_url, str(local_root)], check=True, **_nt)  # noqa: S603, S607
            except (OSError, subprocess.SubprocessError) as e:
                print(f"[setup] Failed to clone '{name}': {e}", file=sys.stderr)

        if local_root.is_dir():
            if (local_root / "pyproject.toml").is_file():
                print(f"[setup] Running 'uv sync' in {local_root}...")
                try:
                    from tqdaemon.win_console import hide_console_check_output_kwargs

                    _nt = hide_console_check_output_kwargs()
                    subprocess.run(["uv", "sync"], cwd=str(local_root), **_nt)  # noqa: S607
                except (OSError, subprocess.SubprocessError) as e:
                    print(f"[setup] Failed to run 'uv sync': {e}", file=sys.stderr)

        new_projects[name] = {
            **(existing.get(name) or {}),
            "root": str(local_root),
            "git_url": git_url,
        }

    import yaml

    # Keep projects registered only on this worker; the master list adds/updates, never prunes.
    merged = {**{k: v for k, v in existing.items() if k not in new_projects}, **new_projects}
    reg_p.write_text(yaml.dump({"projects": merged}, default_flow_style=False), encoding="utf-8")
    print(f"[setup] Successfully wrote projects configuration to: {reg_p}")

    import secrets as _secrets

    # C1: preserve existing worker_token if present; generate one on first setup
    worker_yaml_p = home / "worker.yaml"
    existing_token: str | None = None
    if worker_yaml_p.is_file():
        try:
            import yaml as _yaml2

            _existing_conf = _yaml2.safe_load(worker_yaml_p.read_text(encoding="utf-8")) or {}
            existing_token = str(_existing_conf.get("worker_token") or "").strip() or None
        except (OSError, AttributeError, _yaml2.YAMLError):
            pass
    worker_token = existing_token or _secrets.token_hex(32)
    worker_conf = {
        "master_url": master_url,
        "worker_id": worker_id or platform.node(),
        "worker_token": worker_token,
    }
    worker_yaml_p.write_text(yaml.dump(worker_conf, default_flow_style=False), encoding="utf-8")
    print(f"[setup] Saved worker configuration to: {worker_yaml_p}")
