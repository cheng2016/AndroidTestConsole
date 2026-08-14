# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import threading
import time
from typing import Any, Callable, Optional

from device import Device
from logcat import LogcatMonitor
from reporter import Reporter


OPEN_FAIL_TEXTS = (
    "无法打开",
    "打开失败",
    "没有可以打开",
    "可能已损坏",
    "暂不支持",
)


class StepFail(Exception):
    def __init__(self, message: str, kind: str = "ui"):
        super().__init__(message)
        self.kind = kind


def apply_permissions(device: Device, package: str, profile: dict[str, Any], log: Callable[[str], None]) -> None:
    perms = profile.get("permissions") or {}
    for perm in perms.get("grant") or []:
        try:
            device.grant(package, perm)
            log(f"已授权 {perm}")
        except Exception as exc:
            log(f"授权失败 {perm}：{exc}")
    for op in perms.get("appops") or []:
        try:
            device.appops(package, op, "allow")
            log(f"appops {op}=allow")
        except Exception as exc:
            log(f"appops 失败 {op}：{exc}")


def harvest(
    device: Device,
    logcat: LogcatMonitor,
    reporter: Reporter,
    source: str,
) -> None:
    activity = device.current_activity()
    reporter.note_activity(activity)
    for crash in logcat.drain_issues(source=source):
        shot = reporter.next_shot_path(crash.kind)
        try:
            device.screenshot(shot)
        except Exception:
            shot = None
        extra: list = []
        if shot and shot.exists():
            extra.append(shot)
        event_dir = reporter.events / f"pull_{crash.fingerprint}"
        if crash.kind == "anr":
            extra.extend(device.collect_anr_files(event_dir))
            extra.extend(device.collect_dropbox(event_dir, reporter.package, ["data_app_anr", "system_app_anr"]))
        else:
            extra.extend(device.collect_dropbox(event_dir, reporter.package, ["data_app_crash", "data_app_native_crash", "system_app_crash"]))
            if "Fatal signal" in (crash.stack or "") or "DEBUG" in (crash.stack or ""):
                extra.extend(device.collect_tombstones(event_dir))
        files = reporter.save_event_bundle(
            crash.kind,
            crash.fingerprint,
            stack=crash.stack,
            logcat_tail=logcat.dump_tail(250),
            extra_files=extra,
        )
        reporter.add_issue(
            crash.kind,
            crash.title,
            crash.fingerprint,
            activity=activity,
            stack=crash.stack or (f"见 {files[0]['name']}" if files else ""),
            screenshot=shot,
            source=source,
            files=files,
            persist=True,
        )
        folder = files[0]["path"].rsplit("/", 1)[0] if files else reporter.events.name
        device.log(f"已保存{crash.kind.upper()}：reports/{reporter.package}/{folder}")


TRANSIENT_PACKAGES = {
    "",
    "com.android.systemui",
    "android",
}

CHOOSER_HINTS = (
    "intentresolver",
    "resolver",
    "chooser",
    "permissioncontroller",
    "packageinstaller",
)


def start_package_guard(
    device: Device,
    package: str,
    log: Callable[[str], None],
    launch: Optional[str] = None,
    stop: Optional[threading.Event] = None,
) -> threading.Event:
    halt = threading.Event()

    def loop() -> None:
        misses = 0
        while not halt.is_set() and not (stop and stop.is_set()):
            try:
                now = device.current_package()
            except Exception:
                time.sleep(0.8)
                continue
            if not now or now == package or "systemui" in now:
                misses = 0
                time.sleep(0.65)
                continue
            misses += 1
            if misses < 2:
                time.sleep(0.3)
                continue
            log(f"已离开目标应用（现在在 {now}），立刻拉回 {package}")
            try:
                device.bring_to_front(package, launch)
            except Exception as exc:
                log(f"拉回失败：{exc}")
            misses = 0
            time.sleep(0.45)

    threading.Thread(target=loop, daemon=True).start()
    return halt


def ensure_in_package(
    device: Device,
    package: str,
    log: Callable[[str], None],
    reporter: Reporter,
    launch: Optional[str] = None,
) -> bool:
    current = device.current_package()
    if current == package:
        return True
    if current in TRANSIENT_PACKAGES or not current:
        time.sleep(0.2)
        device.invalidate()
        current = device.current_package()
        if not current or current == package:
            return True
    activity = device.current_activity()
    blob = f"{current} {activity}".lower()
    if any(h in blob for h in CHOOSER_HINTS) or current == "android":
        log(f"系统弹层（{current}），按返回回到 {package}，不回桌面")
        device.back()
        time.sleep(0.15)
        if device.current_package() == package:
            return True
    if current != package:
        log(f"已离开目标应用（现在在 {current}），直接拉回 {package}，不经过桌面")
        reporter.add_issue(
            "permission",
            f"跳出到 {current}",
            hashlib.sha1(f"leave|{package}|{current}".encode()).hexdigest()[:12],
            activity=activity,
            detail=f"操作后进入 {current}，已拉回目标应用",
            source="遍历",
        )
    device.bring_to_front(package, launch)
    if device.current_package() == package:
        return True
    device.force_stop(package)
    device.launch(package, launch)
    return device.current_package() == package


def run_checklist(
    device: Device,
    package: str,
    profile: dict[str, Any],
    reporter: Reporter,
    logcat: LogcatMonitor,
    stop: threading.Event,
    log: Callable[[str], None],
    source: str = "全场景",
    click_ms: int = 20,
) -> None:
    features = profile.get("features") or []
    if not profile.get("allow_file_ops", True):
        features = [f for f in features if not str(f.get("name") or "").startswith("文件操作")]
    if not features:
        log("没有测试清单，跳过清单阶段")
        return
    for feat in features:
        if stop.is_set():
            return
        name = feat.get("name") or "未命名"
        log(f"清单：{name}")
        reporter.log_step(f"清单 {name}")
        try:
            skipped = _run_feature(device, package, feat, stop, log, click_ms)
            harvest(device, logcat, reporter, source)
            if skipped:
                reporter.coverage["features_skip"] += 1
                log(f"跳过：{name}")
            else:
                reporter.coverage["features_ok"] += 1
                log(f"通过：{name}")
        except StepFail as exc:
            harvest(device, logcat, reporter, source)
            reporter.coverage["features_fail"] += 1
            shot = reporter.next_shot_path("feature")
            try:
                device.screenshot(shot)
            except Exception:
                shot = None
            reporter.add_issue(
                exc.kind,
                f"{name}：{exc}",
                hashlib.sha1(f"feat|{package}|{name}|{exc}".encode()).hexdigest()[:12],
                activity=device.current_activity(),
                detail=str(exc),
                screenshot=shot,
                source=source,
            )
            log(f"失败：{name} — {exc}")
            device.launch(package, profile.get("launch") or None)
            time.sleep(max(0.05, int(click_ms) / 1000.0))
        except Exception as exc:
            reporter.coverage["features_fail"] += 1
            log(f"清单异常 {name}：{exc}")
            device.launch(package, profile.get("launch") or None)


def _run_feature(
    device: Device,
    package: str,
    feat: dict[str, Any],
    stop: threading.Event,
    log: Callable[[str], None],
    click_ms: int = 20,
) -> bool:
    for step in feat.get("steps") or []:
        if stop.is_set():
            return False
        op = step.get("op")
        value = step.get("value")
        if op == "skip_if_text":
            text = str(value or "")
            if text and device.has_text(text):
                log(f"出现「{text}」，跳过该功能")
                return True
            continue
        if op == "skip_if_not_text":
            text = str(value or "")
            if text and not device.has_text(text):
                log(f"没有「{text}」，跳过该功能")
                return True
            continue
        if op == "skip_if_not_id":
            rid = str(value or "")
            if rid and not device.has_id(rid):
                log(f"没有控件 {rid}，跳过该功能")
                return True
            continue
        _exec_step(device, package, op, value, log)
        time.sleep(max(0.08, int(click_ms) / 1000.0))
        now = device.current_package()
        if now and now != package:
            device.bring_to_front(package)
    return False


def _exec_step(device: Device, package: str, op: str, value: Any, log: Callable[[str], None]) -> None:
    if op == "click_text":
        log(f"点击文案「{value}」")
        if not device.click_text(str(value)):
            raise StepFail(f"找不到文案 {value}")
    elif op == "click_id":
        log(f"点击 ID {value}")
        if not device.click_id(str(value)):
            raise StepFail(f"找不到 ID {value}")
    elif op == "click_desc":
        log(f"点击描述「{value}」")
        if not device.click_desc(str(value)):
            raise StepFail(f"找不到描述 {value}")
    elif op == "long_click":
        target = str(value or "")
        log(f"长按「{target}」")
        if not device.long_click_text(target):
            raise StepFail(f"找不到长按目标 {target}")
    elif op == "click_contains":
        log(f"点击包含「{value}」")
        if not device.click_contains(str(value)):
            raise StepFail(f"找不到包含 {value} 的文案")
    elif op == "set_text":
        log(f"改输入框为 {value}")
        if not device.set_text(str(value)):
            raise StepFail("找不到输入框")
    elif op == "type":
        if isinstance(value, dict):
            if value.get("id"):
                device.click_id(str(value["id"]))
            text = str(value.get("text") or "")
        else:
            text = str(value or "")
        log(f"输入 {text}")
        device.type_text(text)
    elif op == "swipe":
        direction = str(value or "left")
        log(f"滑动 {direction}")
        device.swipe(direction)
    elif op == "back":
        times = int(value or 1)
        log(f"返回 x{times}")
        for _ in range(max(1, times)):
            if not device.safe_back(package):
                log("已在应用根界面，不再返回以免回到桌面")
                break
    elif op == "wait":
        sec = float(value or 1)
        log(f"等待 {sec}s")
        time.sleep(sec)
    elif op == "assert_id":
        if not any(n.short_id == value or n.rid.endswith("/" + str(value)) for n in device.dump_nodes()):
            raise StepFail(f"断言失败：没有 ID {value}")
    elif op == "assert_text":
        if not device.has_text(str(value)):
            raise StepFail(f"断言失败：没有文案 {value}")
    elif op == "assert_activity":
        act = device.current_activity()
        if str(value) not in act:
            raise StepFail(f"断言失败：当前 {act}，期望包含 {value}")
    elif op == "menu":
        device.menu()
    else:
        log(f"未知步骤 {op}，忽略")
