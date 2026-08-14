# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from device import Adb


CRASH_START = re.compile(
    r"FATAL EXCEPTION|Fatal signal|AndroidRuntime: FATAL|am_crash|DEBUG\s*:\s*\*\*\*\s*\*\*\*\s*Fatal"
)
ANR_RE = re.compile(r"ANR in ([^\s(]+)|am_anr|Application Not Responding|Input dispatching timed out")
PROCESS_RE = re.compile(r"Process: ([^\s,]+)")
EXC_RE = re.compile(r"(?:AndroidRuntime|DEBUG)\s*:\s+([\w.]+(?:Exception|Error|Violation)(?::.*)?)")
EXC_TYPE_RE = re.compile(r"((?:[a-zA-Z0-9_$]+\.)*[a-zA-Z0-9_$]+(?:Exception|Error))")
APP_FRAME_RE = re.compile(r"at ([^\s(]+)\(")


@dataclass
class CrashIssue:
    kind: str
    title: str
    fingerprint: str
    stack: str
    snippet: str
    process: str = ""
    source: str = ""


class LogcatMonitor:
    def __init__(self, adb: Adb, package: str):
        self.adb = adb
        self.package = package
        self._proc: Optional[subprocess.Popen[str]] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._buffer: deque[str] = deque(maxlen=8000)
        self._issues: list[CrashIssue] = []
        self._seen: set[str] = set()

    def start(self) -> None:
        cmd = [self.adb.adb_bin]
        if self.adb.serial:
            cmd += ["-s", self.adb.serial]
        cmd += [
            "logcat", "-b", "main", "-b", "system", "-b", "crash",
            "-v", "threadtime",
            "AndroidRuntime:E", "DEBUG:I", "ActivityManager:I", "am_crash:I", "am_anr:I", "*:W",
        ]
        self.adb.run("logcat", "-c")
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
        )
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._proc:
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None

    def dump_tail(self, n: int = 80) -> str:
        with self._lock:
            lines = list(self._buffer)[-n:]
        return "\n".join(lines)

    def drain_issues(self, source: str = "") -> list[CrashIssue]:
        with self._lock:
            items = list(self._issues)
            self._issues.clear()
        if source:
            for item in items:
                item.source = source
        return items

    def _read(self) -> None:
        assert self._proc and self._proc.stdout
        collecting: list[str] = []
        kind = ""
        idle_since = time.time()
        while not self._stop.is_set():
            line = self._proc.stdout.readline()
            if not line:
                if self._proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            line = line.rstrip("\n")
            with self._lock:
                self._buffer.append(line)
            if CRASH_START.search(line) or ("AndroidRuntime" in line and "FATAL" in line):
                if collecting:
                    self._commit(kind or "crash", collecting)
                collecting = [line]
                kind = "crash"
                idle_since = time.time()
                continue
            if ANR_RE.search(line) or ("ActivityManager" in line and "ANR" in line):
                if collecting:
                    self._commit(kind or "crash", collecting)
                collecting = [line]
                kind = "anr"
                idle_since = time.time()
                continue
            if collecting:
                limit = 220 if kind == "anr" else 90
                idle_limit = 3.0 if kind == "anr" else 1.6
                cont = (
                    "at " in line
                    or "Caused by" in line
                    or "Process:" in line
                    or "PID:" in line
                    or "Reason:" in line
                    or line.lstrip().startswith("Cmd line:")
                )
                if (time.time() - idle_since > idle_limit) and not cont:
                    self._commit(kind, collecting)
                    collecting = []
                    kind = ""
                else:
                    collecting.append(line)
                    idle_since = time.time()
                    if len(collecting) > limit:
                        self._commit(kind, collecting)
                        collecting = []
                        kind = ""
        if collecting:
            self._commit(kind or "crash", collecting)

    def _commit(self, kind: str, lines: list[str]) -> None:
        blob = "\n".join(lines)
        process = ""
        m = PROCESS_RE.search(blob)
        if m:
            process = m.group(1)
        anr = ANR_RE.search(blob)
        if anr:
            process = process or anr.group(1)
            kind = "anr"
        if self.package and process and self.package not in process and self.package not in blob:
            return
        if self.package and process == "" and self.package not in blob:
            # Native crash / DEBUG may mention the process later
            if "Fatal signal" in blob and self.package.split(".")[-1] not in blob:
                return
        exc_type = "Crash"
        em = EXC_TYPE_RE.search(blob)
        if em:
            exc_type = em.group(1)
        elif kind == "anr":
            exc_type = "ANR"
        frame = ""
        for line in lines:
            fm = APP_FRAME_RE.search(line)
            if fm and self.package.split(".")[0] in fm.group(1):
                frame = fm.group(1)
                break
            if fm and any(part in fm.group(1) for part in self.package.split(".")[-2:]):
                frame = fm.group(1)
                break
        if not frame:
            for line in lines:
                fm = APP_FRAME_RE.search(line)
                if fm:
                    frame = fm.group(1)
                    break
        title = f"{exc_type}" + (f" @ {frame}" if frame else "")
        if kind == "anr":
            title = f"ANR in {process or self.package}"
        raw = f"{self.package}|{kind}|{exc_type}|{frame}"
        fingerprint = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
        with self._lock:
            if fingerprint in self._seen:
                # still record occurrence via reporter merge; skip duplicate in-flight
                issue = CrashIssue(
                    kind="anr" if kind == "anr" else "crash",
                    title=title,
                    fingerprint=fingerprint,
                    stack=blob[-4000:],
                    snippet="\n".join(lines[:12]),
                    process=process or self.package,
                )
                self._issues.append(issue)
                return
            self._seen.add(fingerprint)
            self._issues.append(
                CrashIssue(
                    kind="anr" if kind == "anr" else "crash",
                    title=title,
                    fingerprint=fingerprint,
                    stack=blob[-4000:],
                    snippet="\n".join(lines[:12]),
                    process=process or self.package,
                )
            )
