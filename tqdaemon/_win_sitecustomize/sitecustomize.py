"""Auto-imported via PYTHONPATH when tqdaemon starts a Windows task.

Console-subsystem grandchildren (e.g. go.exe spawned from a Python task script)
allocate a visible console unless CreateProcess gets CREATE_NO_WINDOW. The runner
already sets that flag on the root process; this patches subprocess so nested
spawns inherit the same behavior.

After patching, this directory is removed from ``os.environ["PYTHONPATH"]`` so
grandchild interpreters (PyInstaller analysis, etc.) do not re-import the hook
or bundle ``sitecustomize``. The in-process ``Popen`` patch still covers children
of this interpreter. Tasks that must not patch at all set YAML ``site_hooks: false``.
"""

from __future__ import annotations

import os
import subprocess

if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
    _real_popen = subprocess.Popen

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
            super().__init__(*args, **kwargs)

    subprocess.Popen = _PopenNoWindow  # type: ignore[assignment]

    # Drop ourselves from PYTHONPATH so nested Python processes do not inherit the hook.
    _here = os.path.dirname(os.path.abspath(__file__))
    _pp = os.environ.get("PYTHONPATH", "")
    if _pp:
        _kept = [
            p for p in _pp.split(os.pathsep) if p and os.path.normcase(os.path.abspath(p)) != os.path.normcase(_here)
        ]
        if _kept:
            os.environ["PYTHONPATH"] = os.pathsep.join(_kept)
        else:
            os.environ.pop("PYTHONPATH", None)
