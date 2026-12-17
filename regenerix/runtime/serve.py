"""Runs `python -m <module> <args>` so that Ctrl+Break on Windows ends it like Ctrl+C.

uvicorn shuts down gracefully on SIGBREAK, then re-raises the signal; Windows' default action for it
kills the process before atexit hooks run, so coverage data is lost. Turning it into KeyboardInterrupt
lets the process unwind normally.   python -m regenerix.runtime.serve uvicorn app:app --port 8001
"""

from __future__ import annotations

import runpy
import signal
import sys


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def main() -> None:
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _interrupt)
    module = sys.argv[1]
    sys.argv = [module, *sys.argv[2:]]
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
