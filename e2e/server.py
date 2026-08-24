# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import atexit
import ctypes
import os
import signal
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
TESTS = ROOT.parent
REPORTS = TESTS / "reports"
WEB = ROOT / "web"
RECENT_PATH = TESTS / "recent_packages.json"
LIFECYCLE_LOG = TESTS / "last-run.log"
sys.path.insert(0, str(ROOT))

from crawler import crawl  # noqa: E402
from device import Adb, AdbError, Device, find_adb, list_serials, list_third_party_apps  # noqa: E402
from logcat import LogcatMonitor  # noqa: E402
from monkey import run_monkey_loop  # noqa: E402
from profile import load_profile, save_profile  # noqa: E402
from reporter import Reporter, load_bugs, load_latest  # noqa: E402
from runner import apply_permissions, ensure_in_package, harvest, run_checklist, start_package_guard  # noqa: E402


def format_duration(minutes: float) -> str:
    if minutes <= 0:
        return "不限（点停止才结束）"
    total = int(round(float(minutes) * 60))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days:
        parts.append(f"{days} 天")
    if hours:
        parts.append(f"{hours} 小时")
    if mins or not parts:
        parts.append(f"{mins} 分钟")
    return "".join(parts)

app = FastAPI(title="Android E2E Console")
_lock = threading.Lock()
_job: Optional["Job"] = None
_shutdown_requested = threading.Event()
_watchdog_stop = threading.Event()
_uvicorn_server = None
_console_handler_ref = None
_lifecycle_lock = threading.Lock()


def lifecycle_log(message: str) -> None:
    """Write shutdown/startup diagnostics somewhere that survives a closed CMD."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{now}] [server pid={os.getpid()} ppid={os.getppid()}] {message}"
    try:
        with _lifecycle_lock:
            with LIFECYCLE_LOG.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        # Logging must never prevent the service from shutting down.
        pass
    try:
        print(line, flush=True)
    except Exception:
        # Closing a console can invalidate stdout while the watchdog is still
        # running; diagnostics must never interfere with shutdown.
        pass


def _windows_process_exists(pid: int) -> bool:
    if os.name != "nt" or pid <= 0:
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code)))
        kernel32.CloseHandle(handle)
        return ok and code.value == 259  # STILL_ACTIVE
    except Exception as exc:
        lifecycle_log(f"父进程检查失败 pid={pid}: {exc}")
        return True


def _windows_process_name(pid: int) -> str:
    if os.name != "nt" or pid <= 0:
        return ""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint32(len(buf))
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        kernel32.CloseHandle(handle)
        return Path(buf.value[: size.value]).name.lower() if ok else ""
    except Exception:
        return ""


def _stop_active_job(reason: str) -> None:
    with _lock:
        job = _job
    if not job or job.status != "running":
        lifecycle_log(f"无需停止任务 reason={reason}")
        return
    lifecycle_log(f"请求停止任务 reason={reason} package={job.package}")
    job.stop.set()
    try:
        if job.device:
            killed = job.device.kill_monkey()
            lifecycle_log(f"服务收尾 kill_monkey={killed}")
    except Exception as exc:
        lifecycle_log(f"服务收尾 kill_monkey 失败: {exc}")


def _request_shutdown(reason: str) -> None:
    if not _shutdown_requested.is_set():
        lifecycle_log(f"收到关闭请求: {reason}")
    _shutdown_requested.set()
    server = _uvicorn_server
    if server is not None:
        server.should_exit = True
    # Signal uvicorn first; the cleanup can involve an adb timeout and should
    # not prevent the HTTP server from entering its shutdown phase.
    _stop_active_job(reason)


def _atexit_cleanup() -> None:
    if not _shutdown_requested.is_set():
        lifecycle_log("Python atexit 收尾")
    _shutdown_requested.set()
    _watchdog_stop.set()
    _stop_active_job("Python atexit")


atexit.register(_atexit_cleanup)


def _install_shutdown_handlers() -> None:
    """Handle Ctrl+C, Ctrl+Break and closing the Windows console window."""
    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, lambda _signum, _frame, name=sig_name: _request_shutdown(name))

    global _console_handler_ref
    if os.name != "nt":
        return
    try:
        handler_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

        def console_handler(code: int) -> bool:
            # CTRL_CLOSE_EVENT is 2. Returning True prevents abrupt process
            # termination and lets uvicorn run its shutdown hooks.
            if code in (0, 2, 5, 6):  # Ctrl-C, close, logoff, shutdown
                _shutdown_requested.set()
                return True
            return False

        _console_handler_ref = handler_type(console_handler)
        if not ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_handler_ref, True):
            lifecycle_log("注册 Windows 控制台关闭处理器失败")
        else:
            lifecycle_log("已注册 Windows 控制台关闭处理器")
    except Exception as exc:
        lifecycle_log(f"注册 Windows 控制台关闭处理器异常: {exc}")


def _start_shutdown_watchdog(server) -> threading.Thread:
    parent_pid = os.getppid()
    parent_name = _windows_process_name(parent_pid)
    # Only infer a closed parent for shell-launched Windows sessions. An IDE
    # or Explorer can remain alive after its console is closed.
    watch_parent = os.name == "nt" and parent_name in {"cmd.exe", "powershell.exe", "pwsh.exe"}
    lifecycle_log(f"启动监测 parent_pid={parent_pid} parent={parent_name or 'unknown'} watch_parent={watch_parent}")

    def watch() -> None:
        while not _watchdog_stop.wait(0.5):
            if _shutdown_requested.is_set():
                lifecycle_log("检测到待处理关闭事件，通知 uvicorn 退出")
                server.should_exit = True
                _stop_active_job("控制台关闭事件")
                return
            if watch_parent and not _windows_process_exists(parent_pid):
                lifecycle_log(f"检测到父进程已退出 pid={parent_pid}，主动关闭服务")
                _request_shutdown("父 CMD/PowerShell 已退出")
                return

    thread = threading.Thread(target=watch, name="shutdown-watchdog", daemon=True)
    thread.start()
    return thread


class Job:
    def __init__(self, body: "RunRequest"):
        self.body = body
        self.stop = threading.Event()
        self.logs: list[dict[str, str]] = []
        self.status = "running"
        self.error = ""
        self.package = body.package
        self.mode = body.mode
        self.thread = threading.Thread(target=self._run, daemon=True)
        self._log_cv = threading.Condition()
        self._log_i = 0
        self.started_at = time.time()
        self.max_minutes = float(body.max_minutes or 0)
        self.deadline = None if self.max_minutes <= 0 else self.started_at + self.max_minutes * 60
        self.device: Optional[Device] = None

    def start(self) -> None:
        lifecycle_log(f"任务线程启动 package={self.package} mode={self.mode}")
        self.thread.start()

    def log(self, message: str) -> None:
        item = {"t": datetime.now().strftime("%m-%d %H:%M:%S"), "m": message}
        with self._log_cv:
            self.logs.append(item)
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]
            self._log_i += 1
            self._log_cv.notify_all()
        try:
            print(f"[{item['t']}] {message}", flush=True)
        except Exception:
            # A closed CMD may invalidate stdout before the worker has
            # finished its final cleanup; the web log still has the entry.
            pass

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        elapsed = max(0, int(now - self.started_at))
        if self.deadline is None:
            remain_text = "不限时长"
        else:
            remain_text = "剩余 " + format_duration(max(0, self.deadline - now) / 60)
        return {
            "status": self.status,
            "mode": self.mode,
            "package": self.package,
            "error": self.error,
            "logs": self.logs[-400:],
            "elapsed_sec": elapsed,
            "remain_text": remain_text,
            "max_minutes": self.max_minutes,
        }

    def _run(self) -> None:
        reporter: Optional[Reporter] = None
        logcat: Optional[LogcatMonitor] = None
        device: Optional[Device] = None
        guard = None
        try:
            serials = list_serials()
            if not serials:
                raise AdbError("没有已授权的 Android 设备。打开 USB 调试后点刷新。")
            serial = serials[0]
            self.log(f"设备 {serial}")
            device = Device(serial=serial, log=self.log)
            self.device = device
            device.keep_awake()
            self.log("已保持屏幕常亮，并隐藏系统栏，避免随机点到 Home 回桌面")
            remember_package(self.package)
            profile = load_profile(self.package)
            if self.body.profile:
                profile = save_profile(self.package, self.body.profile)
            profile["allow_file_ops"] = bool(self.body.allow_file_ops)
            if profile["allow_file_ops"]:
                self.log("文件操作：会新建 e2e_op 测试文件并收藏/重命名，不删除、不移动")
            apply_permissions(device, self.package, profile, self.log)
            run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
            reporter = Reporter(REPORTS, self.package, self.mode, run_id)
            logcat = LogcatMonitor(device.adb, self.package)
            logcat.start()
            device.force_stop(self.package)
            device.launch(self.package, profile.get("launch") or None)
            self.log(f"已启动 {self.package}")
            self.log(f"计划时长：{format_duration(self.max_minutes)}")
            guard = start_package_guard(
                device, self.package, self.log,
                launch=profile.get("launch") or None, stop=self.stop,
            )
            harvest(device, logcat, reporter, "启动")

            run_list = bool(self.body.run_checklist if self.body.run_checklist is not None else profile.get("run_checklist", True))
            source_map = {"full": "全场景", "monkey": "Monkey", "hybrid": "交叉"}
            source = source_map.get(self.mode, self.mode)

            if self.mode in ("full", "hybrid") and run_list:
                run_checklist(
                    device, self.package, profile, reporter, logcat, self.stop, self.log,
                    source=source, click_ms=self.body.click_ms,
                )
                device.launch(self.package, profile.get("launch") or None)
                time.sleep(max(0.05, self.body.click_ms / 1000.0))

            if self.mode == "monkey":
                launch = profile.get("launch") or None

                def after_round(n: int) -> None:
                    reporter.coverage["monkey_events"] += n
                    harvest(device, logcat, reporter, "Monkey")
                    if device.current_package() and device.current_package() != self.package:
                        ensure_in_package(device, self.package, self.log, reporter, launch)

                n = run_monkey_loop(
                    device,
                    self.package,
                    self.body.monkey_count,
                    self.body.throttle_ms,
                    self.stop,
                    self.log,
                    max_minutes=self.max_minutes,
                    ignore_crashes=self.body.ignore_crashes,
                    after_round=after_round,
                    launch=launch,
                )
                reporter.coverage["monkey_events"] = max(reporter.coverage.get("monkey_events", 0), n)
                harvest(device, logcat, reporter, "Monkey")
            elif self.mode == "full":
                crawl(
                    device,
                    self.package,
                    profile,
                    reporter,
                    logcat,
                    self.stop,
                    self.log,
                    hybrid=False,
                    max_minutes=self.body.max_minutes,
                    click_ms=self.body.click_ms,
                    list_limit=self.body.list_limit,
                    source="全场景",
                )
            elif self.mode == "hybrid":
                crawl(
                    device,
                    self.package,
                    profile,
                    reporter,
                    logcat,
                    self.stop,
                    self.log,
                    hybrid=True,
                    burst=self.body.burst,
                    throttle_ms=self.body.throttle_ms,
                    max_minutes=self.body.max_minutes,
                    click_ms=self.body.click_ms,
                    list_limit=self.body.list_limit,
                    source="交叉",
                )
            else:
                raise RuntimeError(f"未知模式 {self.mode}")

            harvest(device, logcat, reporter, source)
            if self.stop.is_set():
                self.log("任务已停止")
                reporter.finalize("已停止")
                self.status = "stopped"
            else:
                self.log("任务完成，报告已写入 reports/")
                reporter.finalize("完成")
                self.status = "done"
        except Exception as exc:
            self.error = str(exc)
            self.log(f"出错：{exc}")
            self.log(traceback.format_exc()[-1500:])
            if reporter:
                reporter.finalize(f"出错：{exc}")
            self.status = "error"
        finally:
            lifecycle_log(f"任务线程收尾 status={self.status} stop={self.stop.is_set()}")
            if guard:
                guard.set()
            if device:
                try:
                    n = device.kill_monkey()
                    if n:
                        self.log(f"收尾：已杀掉平板上残留的 Monkey（{n}）")
                except Exception:
                    pass
                try:
                    device.restore_awake()
                except Exception:
                    pass
            if logcat:
                logcat.stop()
            with self._log_cv:
                self._log_cv.notify_all()


class RunRequest(BaseModel):
    package: str
    mode: str = Field(pattern="^(full|monkey|hybrid)$")
    run_checklist: Optional[bool] = True
    max_minutes: float = Field(default=20, ge=0, le=60 * 24 * 60)
    monkey_count: int = 1000
    throttle_ms: int = 300
    burst: int = 40
    ignore_crashes: bool = True
    allow_file_ops: bool = True
    click_ms: int = 20
    list_limit: int = 40
    profile: Optional[dict[str, Any]] = None


@app.get("/api/device")
def api_device() -> dict[str, Any]:
    adb_bin = find_adb()
    if not adb_bin:
        return {"ok": False, "error": "未找到 adb。请安装 platform-tools 并加入 PATH。", "devices": [], "adb": None}
    try:
        serials = list_serials(adb_bin)
    except AdbError as exc:
        return {"ok": False, "error": str(exc), "devices": [], "adb": adb_bin}
    return {"ok": True, "error": None if serials else "没有已连接且已授权的设备", "devices": serials, "adb": adb_bin}


def load_recent() -> list[dict[str, str]]:
    if not RECENT_PATH.exists():
        return []
    try:
        data = json.loads(RECENT_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def remember_package(package: str, label: str = "") -> list[dict[str, str]]:
    pkg = (package or "").strip()
    if not pkg:
        return load_recent()
    items = [x for x in load_recent() if (x.get("package") or "") != pkg]
    items.insert(0, {
        "package": pkg,
        "label": label or pkg,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
    })
    items = items[:20]
    RECENT_PATH.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return items


class RecentBody(BaseModel):
    package: str
    label: str = ""


@app.get("/api/recent")
def api_recent() -> dict[str, Any]:
    return {"ok": True, "recent": load_recent()}


@app.post("/api/recent")
def api_remember(body: RecentBody) -> dict[str, Any]:
    return {"ok": True, "recent": remember_package(body.package, body.label)}


@app.get("/api/apps")
def api_apps() -> dict[str, Any]:
    try:
        serials = list_serials()
        if not serials:
            return {"ok": False, "error": "没有设备", "apps": []}
        adb = Adb(serial=serials[0])
        apps = list_third_party_apps(adb)
        return {"ok": True, "error": None, "apps": apps}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "apps": []}


@app.get("/api/profile/{package}")
def api_get_profile(package: str) -> dict[str, Any]:
    return {"ok": True, "profile": load_profile(package)}


@app.put("/api/profile/{package}")
def api_put_profile(package: str, body: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "profile": save_profile(package, body)}


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    with _lock:
        if _job is None:
            return {"status": "idle", "mode": None, "package": None, "error": "", "logs": []}
        return _job.snapshot()


@app.post("/api/run")
def api_run(body: RunRequest) -> dict[str, Any]:
    global _job
    with _lock:
        if _job and _job.status == "running":
            raise HTTPException(409, "已有任务在跑")
        if body.mode not in ("full", "monkey", "hybrid"):
            raise HTTPException(400, "mode 必须是 full / monkey / hybrid")
        label = ""
        if isinstance(body.profile, dict):
            label = str(body.profile.get("name") or "")
        remember_package(body.package, label)
        _job = Job(body)
        _job.start()
        return {"ok": True, "status": "running"}


@app.post("/api/stop")
def api_stop() -> dict[str, Any]:
    with _lock:
        if _job and _job.status == "running":
            _job.stop.set()
            _job.log("正在停止，并杀掉平板上的 Monkey…")
            if _job.device:
                try:
                    n = _job.device.kill_monkey()
                    if n:
                        _job.log(f"已杀掉平板上的 Monkey 进程（{n}）")
                    else:
                        _job.log("已发送停止，正在确认平板上的 Monkey 已退出")
                except Exception as exc:
                    _job.log(f"杀 Monkey 失败：{exc}")
            return {"ok": True}
    return {"ok": False, "error": "没有运行中的任务"}


@app.get("/api/report/{package}")
def api_report(package: str) -> dict[str, Any]:
    app_dir = REPORTS / package
    bugs = load_bugs(app_dir)
    latest = load_latest(app_dir)
    return {"ok": True, "bugs": bugs, "latest": latest, "dir": str(app_dir)}


@app.get("/api/report-file/{package}/{path:path}")
def api_report_file(package: str, path: str) -> FileResponse:
    root = (REPORTS / package).resolve()
    target = (root / path).resolve()
    if root not in target.parents and target != root:
        raise HTTPException(404, "文件不存在")
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(target)


@app.get("/api/logs")
def api_logs() -> StreamingResponse:
    def gen():
        last = 0
        while True:
            with _lock:
                job = _job
            if job is None:
                yield f"data: {json.dumps({'t': '', 'm': '待命'}, ensure_ascii=False)}\n\n"
                time.sleep(1)
                continue
            with job._log_cv:
                while last >= len(job.logs) and job.status == "running":
                    job._log_cv.wait(timeout=1.0)
                    break
                new = job.logs[last:]
                last = len(job.logs)
            for item in new:
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'status': job.status}, ensure_ascii=False)}\n\n"
            if job.status != "running":
                break
            time.sleep(0.2)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=str(WEB)), name="static")


@app.on_event("shutdown")
async def on_app_shutdown() -> None:
    """Stop active Android/ADB work before uvicorn releases the port."""
    lifecycle_log("uvicorn shutdown hook 开始")
    _watchdog_stop.set()
    _stop_active_job("uvicorn shutdown")
    with _lock:
        job = _job
    if job and job.thread.is_alive():
        lifecycle_log("等待任务线程结束（最多 8 秒）")
        job.thread.join(timeout=8)
        lifecycle_log(f"任务线程 alive={job.thread.is_alive()} status={job.status}")
    lifecycle_log("uvicorn shutdown hook 完成")


def main() -> None:
    global _uvicorn_server
    import uvicorn

    REPORTS.mkdir(parents=True, exist_ok=True)
    _install_shutdown_handlers()
    lifecycle_log("服务进程启动")
    print("测试台已启动： http://127.0.0.1:8765", flush=True)
    print(f"崩溃/ANR 文件目录： {REPORTS}", flush=True)
    print("请保持本窗口开着。关掉窗口服务就停。", flush=True)

    def open_browser() -> None:
        time.sleep(1.2)
        try:
            webbrowser.open("http://127.0.0.1:8765")
        except Exception as exc:
            print(f"自动打开浏览器失败，请手动访问：{exc}", flush=True)

    threading.Thread(target=open_browser, name="open-browser", daemon=True).start()
    config = uvicorn.Config(app, host="127.0.0.1", port=8765, log_level="info")
    _uvicorn_server = uvicorn.Server(config)
    _start_shutdown_watchdog(_uvicorn_server)
    try:
        _uvicorn_server.run()
    except BaseException as exc:
        lifecycle_log(f"uvicorn.run 异常: {type(exc).__name__}: {exc}")
        raise
    finally:
        _watchdog_stop.set()
        lifecycle_log(f"服务进程退出 should_exit={_uvicorn_server.should_exit}")
        _uvicorn_server = None


if __name__ == "__main__":
    main()
