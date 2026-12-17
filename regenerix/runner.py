"""Starting the system under test and running pytest suites as subprocesses."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import REPO_ROOT
from .project import Project


class ServerError(RuntimeError):
    pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def base_env(project: Project, extra_pythonpath: list[Path] | None = None) -> dict[str, str]:
    paths = [str(p) for p in (extra_pythonpath or [])] + [str(REPO_ROOT), str(project.pythonpath)]
    env = {**os.environ, **project.env}
    env["PYTHONPATH"] = os.pathsep.join(paths + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


@contextmanager
def serve(project: Project, ui_version: str | None = None, coverage_file: Path | None = None) -> Iterator[str]:
    """Start the app on a free port, wait until healthy, yield its base URL, stop it cleanly."""
    port = free_port()
    args = [a.replace("{port}", str(port)) for a in project.serve_args]
    cmd = [sys.executable]
    if coverage_file is not None:
        cmd += ["-m", "coverage", "run", "--branch", f"--source={project.coverage_source}", f"--data-file={coverage_file}"]
    if sys.platform == "win32":
        cmd += ["-m", "regenerix.runtime.serve"]  # makes Ctrl+Break a clean exit, see that module
    else:
        cmd += ["-m"]
    cmd += [project.serve_module, *args]
    env = base_env(project)
    if ui_version and project.ui_version_env:
        env[project.ui_version_env] = ui_version
    # On Windows a child can only be interrupted gracefully with CTRL_BREAK_EVENT, which needs its own process group.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    # Server output goes to a file: an unread pipe fills up after a few hundred log lines and freezes the server.
    log = tempfile.NamedTemporaryFile(prefix="regenerix-server-", suffix=".log", delete=False)  # noqa: SIM115
    log_path = Path(log.name)
    proc = subprocess.Popen(cmd, cwd=project.root, env=env, stdout=log, stderr=subprocess.STDOUT,  # noqa: S603
                            creationflags=flags)  # fmt: skip
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise ServerError(f"App exited during startup:\n{_tail(log_path)}")
            try:
                if httpx.get(base_url + project.health, timeout=1).status_code < 500:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            raise ServerError("App did not become healthy within 30 s")
        yield base_url
    finally:
        if proc.poll() is None:
            # graceful, so coverage data is flushed (Popen.send_signal rejects SIGINT on Windows)
            proc.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        log.close()
        log_path.unlink(missing_ok=True)


def _tail(path: Path, n: int = 2000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-n:]
    except OSError:
        return ""


@dataclass
class TestOutcome:
    nodeid: str
    name: str
    file: str
    outcome: str  # passed | failed | error | skipped
    message: str = ""
    duration_s: float = 0.0


@dataclass
class RunResult:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    duration_s: float = 0.0
    exit_code: int = 0
    tests: list[TestOutcome] = field(default_factory=list)
    output_tail: str = ""

    @property
    def total(self) -> int:
        return self.passed + self.failed + self.errors + self.skipped

    def failing(self) -> list[TestOutcome]:
        return [t for t in self.tests if t.outcome in ("failed", "error")]


def parse_junit(path: Path) -> list[TestOutcome]:
    if not path.exists():
        return []
    root = ET.parse(path).getroot()  # noqa: S314 - produced by our own pytest run
    out = []
    for case in root.iter("testcase"):
        classname = case.get("classname", "")
        name = case.get("name", "")
        file = classname.replace(".", "/") + ".py" if classname else ""
        nodeid = f"{file}::{name}"
        outcome, message = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = case.find(tag)
            if el is not None:
                outcome = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                message = ((el.get("message") or "") + "\n" + (el.text or "")).strip()[:4000]
                break
        out.append(TestOutcome(nodeid, name, file, outcome, message, float(case.get("time", 0) or 0)))
    return out


def run_pytest(
    suite_dir: Path,
    env: dict[str, str],
    junit: Path,
    marker: str | None = None,
    extra: list[str] | None = None,
    timeout: int = 600,
    coverage_file: Path | None = None,
    coverage_source: str | None = None,
) -> RunResult:
    junit.parent.mkdir(parents=True, exist_ok=True)
    junit.unlink(missing_ok=True)
    cmd = [sys.executable]
    if coverage_file is not None:
        cmd += ["-m", "coverage", "run", "--branch", f"--source={coverage_source}", f"--data-file={coverage_file}"]
    cmd += ["-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={junit}", "-o", "junit_family=xunit1"]
    if marker:
        cmd += ["-m", marker]
    cmd += extra or []
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=suite_dir, env=env, capture_output=True, text=True, timeout=timeout)  # noqa: S603
        code, out = proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as exc:
        code, out = 124, f"pytest timed out after {timeout}s\n{exc.stdout or ''}"
    res = RunResult(duration_s=round(time.monotonic() - start, 2), exit_code=code, output_tail="\n".join(out.splitlines()[-40:]))
    res.tests = parse_junit(junit)
    for t in res.tests:
        if t.outcome == "passed":
            res.passed += 1
        elif t.outcome == "failed":
            res.failed += 1
        elif t.outcome == "error":
            res.errors += 1
        else:
            res.skipped += 1
    if code not in (0, 1, 5) and not res.tests:
        res.errors += 1  # collection/usage error: surface it instead of reporting an empty green run
    return res


def merge(a: RunResult, b: RunResult) -> RunResult:
    return RunResult(
        a.passed + b.passed, a.failed + b.failed, a.errors + b.errors, a.skipped + b.skipped,
        round(a.duration_s + b.duration_s, 2), max(a.exit_code, b.exit_code), a.tests + b.tests,
        (a.output_tail + "\n" + b.output_tail).strip(),
    )  # fmt: skip
