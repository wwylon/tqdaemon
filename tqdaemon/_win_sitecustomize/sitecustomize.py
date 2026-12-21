"""Auto-imported via PYTHONPATH when tqdaemon starts a Windows task.

Console-subsystem grandchildren (e.g. go.exe spawned from a Python task script)
allocate a visible console unless CreateProcess gets CREATE_NO_WINDOW. The runner
already sets that flag on the root process; this patches subprocess so nested
spawns inherit the same behavior.

After patching, this directory is removed from ``os.environ["PYTHONPATH"]`` so
PyInstaller analysis does not bundle ``sitecustomize``. Each spawn then puts the
directory back in the child's own environment, so a nested Python (a grandchild
under ``pythonw``) hides its console programs too. The exception is PyInstaller:
a spawn whose command names it, or any spawn from a process that has imported it,
gets no hook. Tasks that must not patch at all set YAML ``site_hooks: false``.
"""

from __future__ import annotations

import os
import subprocess
import sys

if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
    _real_popen = subprocess.Popen
    _here = os.path.dirname(os.path.abspath(__file__))
    _NAME = os.path.normcase(os.path.basename(_here))

    def _norm(p: str) -> str:
        return os.path.normcase(os.path.abspath(p))

    def _without_us(pp: str) -> list[str]:
        # Drop every copy of this hook dir (a task run from another checkout of tqdaemon gets two).
        return [p for p in pp.split(os.pathsep) if p and os.path.basename(_norm(p).rstrip("\\/")) != _NAME]

    def _is_pyinstaller(args, kwargs) -> bool:  # type: ignore[no-untyped-def]
        if "PyInstaller" in sys.modules:
            return True
        cmd = args[0] if args else kwargs.get("args")
        text = cmd if isinstance(cmd, (str, bytes)) else " ".join(map(str, cmd or ()))
        if isinstance(text, bytes):
            text = text.decode(errors="replace")
        return "pyinstaller" in (text + " " + str(kwargs.get("executable") or "")).lower()

    def _child_env(args, kwargs):  # type: ignore[no-untyped-def]
        """The child's env with this directory first on PYTHONPATH, or None to leave it alone."""
        if len(args) >= 10 or _is_pyinstaller(args, kwargs):  # env passed positionally: leave it
            return None
        env = kwargs.get("env")
        env = dict(os.environ if env is None else env)
        if str(env.get("TQ_SITE_HOOKS", "1")).strip().lower() in ("0", "false", "no", "off"):
            return None
        env["PYTHONPATH"] = os.pathsep.join([_here, *_without_us(env.get("PYTHONPATH", ""))])
        return env

    class _PopenNoWindow(_real_popen):  # type: ignore[misc]
        """subprocess.Popen subclass that forces CREATE_NO_WINDOW on every spawn.

        Must be a class (not a bare function) so that code which subclasses
        subprocess.Popen (e.g. asyncio.windows_utils) still works correctly.
        """

        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            flags = int(kwargs.get("creationflags") or 0)
            kwargs["creationflags"] = flags | subprocess.CREATE_NO_WINDOW
            si = kwargs.get("startupinfo")
            if si is None:
                si = subprocess.STARTUPINFO()
                kwargs["startupinfo"] = si
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = subprocess.SW_HIDE
            # A windowless child gets none of our std handles unless they are passed, so a spawn that redirects
            # nothing would lose its output. (Popen's 4th-6th positionals are stdin/stdout/stderr.)
            if len(args) < 4 and all(kwargs.get(k) is None for k in ("stdin", "stdout", "stderr")):
                for name, fd in (("stdout", 1), ("stderr", 2)):
                    try:
                        os.fstat(fd)
                    except OSError:
                        continue
                    kwargs[name] = fd
            env = _child_env(args, kwargs)
            if env is not None:
                kwargs["env"] = env
            super().__init__(*args, **kwargs)

    subprocess.Popen = _PopenNoWindow  # type: ignore[assignment]

    # Drop ourselves from os.environ's PYTHONPATH (PyInstaller); _child_env adds it back per spawn.
    _pp = os.environ.get("PYTHONPATH", "")
    if _pp:
        _kept = _without_us(_pp)
        if _kept:
            os.environ["PYTHONPATH"] = os.pathsep.join(_kept)
        else:
            os.environ.pop("PYTHONPATH", None)
