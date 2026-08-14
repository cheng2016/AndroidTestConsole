# -*- coding: utf-8 -*-
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from device import Device


def _monkey_args(package: str, count: int, throttle_ms: int, ignore_crashes: bool) -> list[str]:
    args = [
        "monkey",
        "-p",
        package,
        "--pct-touch",
        "45",
        "--pct-motion",
        "20",
        "--pct-pinchzoom",
        "8",
        "--pct-nav",
        "8",
        "--pct-majornav",
        "8",
        "--pct-syskeys",
        "4",
        "--pct-appswitch",
        "4",
        "--pct-anyevent",
        "3",
        "--pct-trackball",
        "0",
        "--pct-flip",
        "0",
        "--pct-permission",
        "0",
        "--throttle",
        str(throttle_ms),
        "-v",
        str(count),
    ]
    if ignore_crashes:
        args[1:1] = ["--ignore-crashes", "--ignore-timeouts", "--ignore-security-exceptions"]
    return args


def _watch_package(
    device: Device,
    package: str,
    launch: Optional[str],
    stop: threading.Event,
    running: Callable[[], bool],
    log: Callable[[str], None],
) -> None:
    misses = 0
    while running() and not stop.is_set():
        try:
            now = device.current_package()
        except Exception:
            time.sleep(0.8)
            continue
        if not now or now == package or "systemui" in now:
            misses = 0
            time.sleep(0.7)
            continue
        misses += 1
        if misses < 2:
            time.sleep(0.35)
            continue
        log(f"Monkey 点到了 {now}，立刻拉回 {package}，不在桌面或其他 App 里继续点")
        try:
            device.bring_to_front(package, launch)
        except Exception as exc:
            log(f"拉回失败：{exc}")
        misses = 0
        time.sleep(0.5)


def run_monkey(
    device: Device,
    package: str,
    count: int,
    throttle_ms: int,
    stop: threading.Event,
    log: Callable[[str], None],
    ignore_crashes: bool = True,
    deadline: Optional[float] = None,
    launch: Optional[str] = None,
) -> int:
    count = max(1, int(count))
    throttle_ms = max(0, int(throttle_ms))
    args = _monkey_args(package, count, throttle_ms, ignore_crashes)
    log(f"Monkey 只测 {package}：含点击/滑动/返回/Home/切应用，出包立刻拉回")
    # Run in a subprocess we can kill on stop
    import subprocess

    cmd = [device.adb.adb_bin]
    if device.adb.serial:
        cmd += ["-s", device.adb.serial]
    cmd += ["shell"] + args
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    emitted = 0
    assert proc.stdout
    guard = threading.Thread(
        target=_watch_package,
        args=(device, package, launch, stop, lambda: proc.poll() is None, log),
        daemon=True,
    )
    guard.start()
    def _stop_remote() -> None:
        n = device.kill_monkey()
        if n:
            log(f"已杀掉平板上的 Monkey 进程（{n}）")
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass

    while True:
        if stop.is_set() or (deadline and time.time() >= deadline):
            _stop_remote()
            log("已停止 Monkey" if stop.is_set() else "本轮已到时长，结束 Monkey")
            break
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(0.05)
            continue
        line = line.rstrip()
        if "Sending event" in line or "Sleeping" in line:
            emitted += 1
            if emitted % 50 == 0:
                log(f"Monkey 已发送约 {emitted} 个事件")
        elif "CRASH" in line or "ANR" in line or "// CRASH" in line:
            log(f"Monkey：{line[:240]}")
        elif line.startswith("arg:") or line.startswith("Events injected"):
            log(line)
    if stop.is_set() or (deadline and time.time() >= deadline):
        _stop_remote()
    code = proc.poll()
    log(f"Monkey 结束（code={code}）")
    return max(emitted, count if code == 0 else emitted)


def run_monkey_loop(
    device: Device,
    package: str,
    count: int,
    throttle_ms: int,
    stop: threading.Event,
    log: Callable[[str], None],
    *,
    max_minutes: float = 0,
    ignore_crashes: bool = True,
    after_round: Optional[Callable[[int], None]] = None,
    launch: Optional[str] = None,
) -> int:
    deadline = None if max_minutes <= 0 else time.time() + float(max_minutes) * 60
    chunk = max(50, min(int(count or 1000), 2000))
    total = 0
    rounds = 0
    last_awake = time.time()
    last_status = time.time()
    if deadline:
        log(f"Monkey 按时长循环：每轮 {chunk} 事件，节流 {throttle_ms}ms，直到时间到或点停止")
    else:
        log(f"Monkey 不限时长：每轮 {chunk} 事件，节流 {throttle_ms}ms，点停止才结束")
    while not stop.is_set():
        if deadline and time.time() >= deadline:
            log("已到设定时长，结束 Monkey")
            break
        rounds += 1
        n = run_monkey(
            device, package, chunk, throttle_ms, stop, log,
            ignore_crashes=ignore_crashes, deadline=deadline, launch=launch,
        )
        total += n
        if after_round:
            try:
                after_round(n)
            except Exception as exc:
                log(f"Monkey 轮次收尾失败：{exc}")
        now = time.time()
        if now - last_awake > 20 * 60:
            device.refresh_awake()
            last_awake = now
        if now - last_status > 5 * 60:
            if deadline:
                left = max(0, int(deadline - now))
                log(f"Monkey 已跑 {rounds} 轮 / {total} 事件，剩余约 {left // 3600} 小时 {(left % 3600) // 60} 分钟")
            else:
                log(f"Monkey 已跑 {rounds} 轮 / {total} 事件（不限时长）")
            last_status = now
        if not ignore_crashes and n <= 0:
            break
    return total


def monkey_burst(
    device: Device,
    package: str,
    count: int,
    throttle_ms: int,
    stop: threading.Event,
    log: Callable[[str], None],
    launch: Optional[str] = None,
) -> int:
    if stop.is_set() or count <= 0:
        return 0
    return run_monkey(device, package, count, throttle_ms, stop, log, ignore_crashes=True, launch=launch)
