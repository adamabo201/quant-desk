"""The environment the ops tests give a bash subprocess, so the shell scripts they drive find a working ``python3``.

On Linux and the Mac, ``python3`` is on PATH and this returns the environment unchanged. On Windows a bare
``python3`` is usually the Microsoft Store alias, which runs nothing ("Python was not found"), so a ``python3`` shim
that execs this interpreter is put first on PATH. Test-only; nothing in the image or a release imports it.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def bash_env(env: dict | None = None) -> dict:
    env = dict(os.environ if env is None else env)
    if os.name != 'nt':
        return env
    shim_dir = Path(tempfile.gettempdir()) / 'ops-python3-shim'
    shim_dir.mkdir(exist_ok=True)
    (shim_dir / 'python3').write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n',
                                      encoding='utf-8', newline='\n')
    env['PATH'] = str(shim_dir) + os.pathsep + env.get('PATH', '')
    return env
