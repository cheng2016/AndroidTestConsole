# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Optional

from device import Device, UiNode
from logcat import LogcatMonitor
from monkey import monkey_burst
from reporter import Reporter
from runner import ensure_in_package, harvest


ALWAYS_DANGEROUS = [
    "卸载",
    "格式化",
    "恢复出厂",
    "清空数据",
    "同意付款",
    "抹掉",
    "factory reset",
    "uninstall",
    "erase",
    "format",
]

FILE_OP_TEXTS = ["删除", "确定删除", "移动到", "移动"]

LEAVE_APP_TEXTS = [
    "分享",
    "用其他应用",
    "用其它应用",
    "打开方式",
    "完成操作",
    "始终",
    "仅此一次",
    "Just once",
    "Always",
    "Open with",
    "安装",
    "卸载",
    "退出应用",
    "关闭应用",
    "结束运行",
]

ROOT_EXIT_TEXTS = [
    "返回",
    "关闭",
    "退出",
    "完成",
    "Back",
    "Close",
    "Navigate up",
    "向上导航",
]

PERMISSION_ALLOW = [
    "允许",
    "始终允许",
    "仅在使用中允许",
    "仅使用期间允许",
    "Allow",
    "WHILE USING THE APP",
    "Allow only while using the app",
]

VIEWER_HINTS = (
    "Viewer", "Player", "Photo", "Gallery", "Preview", "Reader",
    "Image", "Video", "Audio", "Pdf", "Epub", "WebView",
)
HORIZONTAL_HINTS = ("ViewPager", "HorizontalScrollView", "ViewPager2")
MAX_DEPTH = 14


@dataclass
class Action:
    kind: str
    key: str
    label: str
    node: Optional[UiNode] = None
    direction: str = ""


def _dangerous(node: UiNode, extra: list[str]) -> bool:
    blob = f"{node.text} {node.desc}".lower()
    needles = list(ALWAYS_DANGEROUS) + FILE_OP_TEXTS + LEAVE_APP_TEXTS + list(extra or [])
    if (node.text or "").lower().endswith(".apk"):
        return True
    return any(n and n.lower() in blob for n in needles)


def _dismiss_permission(device: Device, log: Callable[[str], None]) -> None:
    xml = device.dump_xml()
    for text in PERMISSION_ALLOW:
        if text in xml:
            if device.click_text(text):
                log(f"点了权限弹窗：{text}")
                time.sleep(0.15)
            return


def _at_root(device: Device, launch: Optional[str]) -> bool:
    current = device.current_activity()
    if not current:
        return False
    launch_act = (launch or "").split("/")[-1]
    if launch_act and launch_act in current:
        return True
    short = current.rsplit(".", 1)[-1]
    return short in {"MainActivity", "LauncherActivity", "HomeActivity"}


def _is_root_exit(node: UiNode) -> bool:
    blob = f"{node.text} {node.desc}".strip()
    return any(blob == t or blob.endswith(t) for t in ROOT_EXIT_TEXTS)


def _is_horizontal(node: UiNode) -> bool:
    if any(h in (node.cls or "") for h in HORIZONTAL_HINTS):
        return True
    x1, y1, x2, y2 = node.bounds
    return node.scrollable and (x2 - x1) > (y2 - y1) * 1.3


def _is_viewer(activity: str) -> bool:
    return any(h.lower() in (activity or "").lower() for h in VIEWER_HINTS)


def crawl(
    device: Device,
    package: str,
    profile: dict[str, Any],
    reporter: Reporter,
    logcat: LogcatMonitor,
    stop: threading.Event,
    log: Callable[[str], None],
    *,
    hybrid: bool = False,
    burst: int = 40,
    throttle_ms: int = 200,
    max_minutes: float = 20,
    click_ms: int = 20,
    list_limit: int = 40,
    source: str = "全场景",
) -> None:
    skip_texts = list(profile.get("skip_texts") or [])
    delay = max(0.08, int(click_ms) / 1000.0)
    per_list = max(0, int(list_limit))
    launch = profile.get("launch") or None
    deadline = None if float(max_minutes) <= 0 else time.time() + float(max_minutes) * 60
    last_awake = time.time()
    last_status = time.time()
    last_harvest = time.time()
    pass_no = 1
    visited: set[str] = set()
    done: set[str] = set()
    monkeyed: set[str] = set()
    last_pid = device.pid_of(package)

    log("自定义遍历：在目标 App 内走完每条操作链（点击 / 长按 / 上下左右滑 / 输入）")
    log("出应用会立刻拉回，不经过桌面；根界面不按系统返回")

    def timed_out() -> bool:
        return stop.is_set() or (deadline is not None and time.time() > deadline)

    def remain_text() -> str:
        if deadline is None:
            return "不限时长"
        left = max(0, int(deadline - time.time()))
        return f"剩余 {left // 86400} 天 {(left % 86400) // 3600} 小时 {(left % 3600) // 60} 分"

    def stay() -> None:
        pkg_now = device.current_package()
        if pkg_now and pkg_now != package:
            ensure_in_package(device, package, log, reporter, launch)

    def tick() -> None:
        nonlocal last_awake, last_status, last_harvest, last_pid
        now = time.time()
        if now - last_awake > 20 * 60:
            device.refresh_awake()
            last_awake = now
        if now - last_status > 5 * 60:
            log(f"第 {pass_no} 轮，{remain_text()}，界面 {len(visited)}，链 {reporter.coverage.get('chains', 0)}")
            last_status = now
        if now - last_harvest > 20:
            harvest(device, logcat, reporter, source)
            last_harvest = now
            pid = device.pid_of(package)
            if last_pid and pid and pid != last_pid:
                reporter.add_issue(
                    "process",
                    "进程被杀后重启",
                    hashlib.sha1(f"pid|{package}|{last_pid}|{pid}".encode()).hexdigest()[:12],
                    activity=device.current_activity(),
                    detail=f"pid {last_pid} -> {pid}",
                    source=source,
                )
                log(f"进程 pid 变化 {last_pid} -> {pid}")
            if pid:
                last_pid = pid

    def snap() -> tuple[str, list[UiNode]]:
        stay()
        device.invalidate()
        return device.snapshot(package)

    def go_back_to(target: str, target_act: str) -> None:
        for _ in range(4):
            stay()
            if _at_root(device, launch) and target_act and target_act not in device.current_activity():
                break
            now, _ = snap()
            if now == target or (target_act and target_act in device.current_activity() and now.split("::")[0] == target.split("::")[0]):
                return
            if not device.safe_back(package):
                break
            time.sleep(delay)
        stay()

    def run_action(action: Action) -> None:
        node = action.node
        if action.kind == "type" and node:
            log(f"输入「{action.label}」")
            device.tap(node.cx, node.cy)
            time.sleep(0.08)
            device.type_text("test")
            reporter.coverage["typed"] += 1
        elif action.kind == "swipe":
            log(f"滑动 {action.direction}（{action.label}）")
            if node:
                device.swipe_in(node.bounds, action.direction)
            else:
                device.swipe(action.direction)
            reporter.coverage["swiped"] += 1
        elif action.kind == "long" and node:
            log(f"长按「{action.label}」")
            device.long_press(node.cx, node.cy, ms=380)
            reporter.coverage["long_pressed"] += 1
        elif action.kind == "double" and node:
            log(f"双击「{action.label}」")
            device.double_tap(node.cx, node.cy)
            reporter.coverage["clicked"] += 1
        else:
            log(f"点击「{action.label}」")
            if node:
                device.tap(node.cx, node.cy)
            reporter.coverage["clicked"] += 1
        reporter.log_step(f"{action.kind}:{action.label} @ {device.current_activity()}")
        time.sleep(delay)
        device.invalidate()
        stay()

    def explore(depth: int) -> None:
        if timed_out() or depth > MAX_DEPTH:
            return
        tick()
        stay()
        _dismiss_permission(device, log)
        try:
            state, nodes = snap()
        except Exception as exc:
            log(f"dump 失败：{exc}")
            time.sleep(0.2)
            return
        reporter.note_activity(device.current_activity())
        if state not in visited:
            visited.add(state)
            reporter.coverage["states"] = len(visited)
            log(f"新界面 {device.current_activity()}（深度 {depth}，已发现 {len(visited)}）")

        at_root = _at_root(device, launch)
        here_act = device.current_activity()
        for action in _plan_actions(nodes, state, done, per_list, at_root, here_act, device.window_size()):
            if timed_out():
                return
            if action.key in done:
                continue
            if action.node and _dangerous(action.node, skip_texts):
                reporter.coverage["skipped"] += 1
                log(f"跳过危险控件「{action.label}」")
                done.add(action.key)
                continue
            done.add(action.key)
            before = state
            before_act = here_act
            run_action(action)
            try:
                after, _ = snap()
            except Exception:
                after = before
            if after != before:
                reporter.coverage["chains"] += 1
                explore(depth + 1)
                go_back_to(before, before_act)
                try:
                    now, _ = snap()
                except Exception:
                    return
                if now.split("::")[0] != before.split("::")[0] and not _at_root(device, launch):
                    return
                state = before
                here_act = before_act

        if hybrid and state not in monkeyed:
            monkeyed.add(state)
            n = monkey_burst(device, package, burst, throttle_ms, stop, log, launch=launch)
            reporter.coverage["monkey_events"] += n
            stay()
            harvest(device, logcat, reporter, "Monkey")

    while not timed_out():
        stay()
        explore(0)
        if timed_out():
            break
        if not _at_root(device, launch):
            device.bring_to_front(package, launch)
            time.sleep(0.3)
        if timed_out():
            break
        pass_no += 1
        visited.clear()
        done.clear()
        monkeyed.clear()
        log(f"本轮操作链已走完，开始第 {pass_no} 轮（{remain_text()}）")
        device.refresh_awake()
        last_awake = time.time()
        device.bring_to_front(package, launch)
        time.sleep(0.3)


def _plan_actions(
    nodes: list[UiNode],
    state: str,
    done: set[str],
    list_limit: int,
    at_root: bool,
    activity: str,
    screen: tuple[int, int],
) -> list[Action]:
    actions: list[Action] = []
    seen: set[str] = set()
    rid_total: dict[str, int] = defaultdict(int)
    for node in nodes:
        if node.short_id:
            rid_total[node.short_id] += 1

    def add(action: Action) -> None:
        if action.key in done or action.key in seen:
            return
        seen.add(action.key)
        actions.append(action)

    sw, sh = screen
    for node in nodes:
        if not node.scrollable:
            continue
        x1, y1, x2, y2 = node.bounds
        if (x2 - x1) < 80 or (y2 - y1) < 80:
            continue
        dirs = ["up", "down"]
        if _is_horizontal(node):
            dirs = ["left", "right"] + dirs
        label = node.label()
        for d in dirs:
            add(Action("swipe", f"{state}|swipe|{node.stable_key}|{d}", f"{label}/{d}", node, d))

    if _is_viewer(activity):
        content = (int(sw * 0.15), int(sh * 0.22), int(sw * 0.85), int(sh * 0.78))
        fake = UiNode("", "", "画面", "Viewer", False, False, False, True, False, True, content, "")
        for d in ("left", "right", "up", "down"):
            add(Action("swipe", f"{state}|viewswipe|{d}", f"画面/{d}", fake, d))
        add(Action("double", f"{state}|double|view", "画面", fake))

    for node in nodes:
        if not node.editable:
            continue
        add(Action("type", f"{state}|type|{node.stable_key}", node.label(), node))

    clickables = [
        n for n in nodes
        if n.clickable or n.long_clickable or n.checkable
    ]
    for node in clickables:
        recycled = bool(node.short_id and rid_total[node.short_id] > 2)
        if recycled and list_limit:
            used = sum(
                1 for k in done
                if k.startswith(f"{state}|") and (f"|click|{node.short_id}|" in k or f"|long|{node.short_id}|" in k)
            )
            used += sum(1 for a in actions if a.node and a.node.short_id == node.short_id and a.kind in ("click", "long"))
            if used >= list_limit:
                continue
        if at_root and _is_root_exit(node):
            continue
        if node.long_clickable:
            add(Action("long", f"{state}|long|{node.stable_key}", node.label(), node))
        if node.clickable or node.checkable:
            add(Action("click", f"{state}|click|{node.stable_key}", node.label(), node))
    return actions
