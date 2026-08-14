# -*- coding: utf-8 -*-
from __future__ import annotations

import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional


ADB_CANDIDATES = [
    "adb",
    r"C:\platform-tools\adb.exe",
    r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe",
    str(Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe"),
    str(Path.home() / "Library/Android/sdk/platform-tools/adb"),
    "/usr/local/bin/adb",
    "/opt/homebrew/bin/adb",
]


def find_adb() -> Optional[str]:
    found = shutil.which("adb")
    if found:
        return found
    for raw in ADB_CANDIDATES[1:]:
        path = Path(raw)
        if path.exists():
            return str(path)
    return None


class AdbError(RuntimeError):
    pass


class Adb:
    def __init__(self, serial: Optional[str] = None, adb_bin: Optional[str] = None):
        self.serial = serial
        self.adb_bin = adb_bin or find_adb()
        if not self.adb_bin:
            raise AdbError("未找到 adb。请安装 Android platform-tools 并加入 PATH。")

    def run(self, *args: str, timeout: int = 40, check: bool = False) -> subprocess.CompletedProcess[str]:
        cmd = [self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += list(args)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        if check and proc.returncode != 0:
            raise AdbError(proc.stderr.strip() or proc.stdout.strip() or "adb 失败")
        return proc

    def shell(self, *args: str, timeout: int = 40) -> str:
        return self.run("shell", *args, timeout=timeout).stdout

    def bytes_out(self, *args: str, timeout: int = 40) -> bytes:
        cmd = [self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += list(args)
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return proc.stdout


def list_serials(adb_bin: Optional[str] = None) -> list[str]:
    bin_path = adb_bin or find_adb()
    if not bin_path:
        raise AdbError("未找到 adb。请安装 Android platform-tools 并加入 PATH。")
    proc = subprocess.run(
        [bin_path, "devices"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    serials = []
    for line in proc.stdout.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serials.append(parts[0])
    return serials


@dataclass
class UiNode:
    rid: str
    text: str
    desc: str
    cls: str
    clickable: bool
    long_clickable: bool
    checkable: bool
    scrollable: bool
    editable: bool
    enabled: bool
    bounds: tuple[int, int, int, int]
    package: str = ""

    @property
    def cx(self) -> int:
        return (self.bounds[0] + self.bounds[2]) // 2

    @property
    def cy(self) -> int:
        return (self.bounds[1] + self.bounds[3]) // 2

    @property
    def key(self) -> str:
        short = self.rid.split("/")[-1] if self.rid else ""
        return f"{short}|{self.text}|{self.desc}|{self.cls}|{self.bounds}"

    @property
    def stable_key(self) -> str:
        short = self.rid.split("/")[-1] if self.rid else ""
        label = self.text or self.desc
        return f"{short}|{label}|{self.cls}"

    @property
    def short_id(self) -> str:
        return self.rid.split("/")[-1] if self.rid else ""

    def label(self) -> str:
        return self.text or self.desc or self.short_id or self.cls.split(".")[-1]


_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def _parse_bounds(raw: str) -> tuple[int, int, int, int]:
    m = _BOUNDS_RE.search(raw or "")
    if not m:
        return (0, 0, 0, 0)
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def parse_hierarchy(xml_text: str) -> list[UiNode]:
    xml_text = xml_text.strip()
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    nodes: list[UiNode] = []
    for el in root.iter():
        attrib = el.attrib
        clickable = attrib.get("clickable") == "true"
        long_clickable = attrib.get("long-clickable") == "true"
        checkable = attrib.get("checkable") == "true"
        scrollable = attrib.get("scrollable") == "true"
        cls = attrib.get("class", "")
        editable = "EditText" in cls
        enabled = attrib.get("enabled", "true") != "false"
        if not (clickable or long_clickable or checkable or scrollable or editable):
            continue
        nodes.append(
            UiNode(
                rid=attrib.get("resource-id", "") or "",
                text=(attrib.get("text") or "").strip(),
                desc=(attrib.get("content-desc") or "").strip(),
                cls=cls,
                clickable=clickable,
                long_clickable=long_clickable,
                checkable=checkable,
                scrollable=scrollable,
                editable=editable,
                enabled=enabled,
                bounds=_parse_bounds(attrib.get("bounds", "")),
                package=attrib.get("package", "") or "",
            )
        )
    return nodes


_FOCUS_PATTERNS = [
    re.compile(r"topResumedActivity=ActivityRecord\{\S+\s+\S+\s+(\S+)/(\S+)"),
    re.compile(r"mResumedActivity:\s+ActivityRecord\{\S+\s+\S+\s+(\S+)/(\S+)"),
    re.compile(r"mCurrentFocus=Window\{[^}]*\s+(\S+)/(\S+)"),
    re.compile(r"mFocusedApp=.*?(\S+)/(\S+)"),
    re.compile(r"^ACTIVITY\s+(\S+)/(\S+)", re.M),
]

SYSTEM_PACKAGES = {
    "com.android.systemui",
    "com.android.launcher",
    "com.android.launcher3",
    "com.google.android.apps.nexuslauncher",
    "com.miui.home",
    "com.mi.android.globallauncher",
    "com.huawei.android.launcher",
    "com.hihonor.android.launcher",
    "com.sec.android.app.launcher",
    "com.oppo.launcher",
    "com.vivo.launcher",
    "com.bbk.launcher2",
    "com.android.settings",
}

NAV_ID_HINTS = ("status_bar", "navigation_bar", "nav_bar", "navbar", "taskbar")
NAV_LABELS = {
    "home", "overview", "recents", "recent apps",
    "主屏幕", "概览", "多任务", "最近任务",
}


def _parse_focus(text: str) -> tuple[str, str]:
    for pat in _FOCUS_PATTERNS:
        m = pat.search(text or "")
        if not m:
            continue
        pkg, act = m.group(1), m.group(2).rstrip("}")
        if not pkg or "/" in pkg or pkg.startswith("Window"):
            continue
        return pkg, act
    return "", ""


def _is_chrome(node: UiNode, screen_w: int, screen_h: int) -> bool:
    pkg = (node.package or "").lower()
    if pkg in SYSTEM_PACKAGES or pkg.endswith(".launcher") or "systemui" in pkg:
        return True
    rid = (node.rid or "").lower()
    if any(hint in rid for hint in NAV_ID_HINTS):
        return True
    label = f"{node.text} {node.desc}".strip().lower()
    if label in NAV_LABELS:
        return True
    x1, y1, x2, y2 = node.bounds
    width, height = x2 - x1, y2 - y1
    if width <= 0 or height <= 0:
        return True
    if y2 <= max(80, int(screen_h * 0.06)) and width > screen_w * 0.5:
        return True
    if y1 >= screen_h - max(140, int(screen_h * 0.10)) and width > screen_w * 0.4 and height < screen_h * 0.18:
        if "systemui" in pkg or not (node.text or node.short_id):
            return True
    return False


def _is_fullscreen_catcher(node: UiNode, screen_w: int, screen_h: int) -> bool:
    x1, y1, x2, y2 = node.bounds
    return (x2 - x1) >= screen_w * 0.92 and (y2 - y1) >= screen_h * 0.80 and not node.editable


def _is_app_target(node: UiNode, package: str, screen_w: int, screen_h: int) -> bool:
    if _is_chrome(node, screen_w, screen_h) or _is_fullscreen_catcher(node, screen_w, screen_h):
        return False
    if package and node.package and node.package != package:
        return False
    return True


class Device:
    def __init__(self, serial: Optional[str] = None, log: Optional[Callable[[str], None]] = None):
        self.adb = Adb(serial=serial)
        self.serial = serial or (list_serials(self.adb.adb_bin) or [None])[0]
        if serial is None:
            self.adb.serial = self.serial
        self.log = log or (lambda _m: None)
        self._u2 = None
        self._u2_tried = False
        self._xml = ""
        self._xml_at = 0.0
        self._focus = ("", "")
        self._focus_at = 0.0
        self._old_timeout = ""
        self._old_stay_on = ""
        self._old_policy = ""
        self._size: Optional[tuple[int, int]] = None

    def _say(self, msg: str) -> None:
        self.log(msg)

    def u2(self):
        if self._u2_tried:
            return self._u2
        self._u2_tried = True
        try:
            import threading

            import uiautomator2 as u2

            self._say("连接 uiautomator2…")
            box: list = []

            def _connect() -> None:
                try:
                    box.append(u2.connect(self.serial))
                except Exception as exc:
                    box.append(exc)

            worker = threading.Thread(target=_connect, daemon=True)
            worker.start()
            worker.join(18)
            if worker.is_alive() or not box:
                self._say("uiautomator2 连接超时，改用 uiautomator dump")
                self._u2 = None
            elif isinstance(box[0], Exception):
                raise box[0]
            else:
                self._u2 = box[0]
                self._u2.implicitly_wait(0.6)
        except Exception as exc:
            self._say(f"uiautomator2 不可用，改用 uiautomator dump：{exc}")
            self._u2 = None
        return self._u2

    def invalidate(self) -> None:
        self._xml = ""
        self._xml_at = 0.0
        self._focus = ("", "")
        self._focus_at = 0.0

    def _focus_pair(self) -> tuple[str, str]:
        now = time.time()
        if now - self._focus_at < 0.12 and self._focus[0]:
            return self._focus
        pkg, act = "", ""
        if self._u2 is not None:
            try:
                info = self._u2.app_current() or {}
                pkg = str(info.get("package") or "")
                act = str(info.get("activity") or "")
            except Exception:
                pkg, act = "", ""
        if not pkg:
            try:
                pkg, act = _parse_focus(self.adb.shell("dumpsys", "activity", "activities"))
            except Exception:
                pkg, act = "", ""
        if not pkg:
            try:
                pkg, act = _parse_focus(self.adb.shell("dumpsys", "window", "displays"))
            except Exception:
                pkg, act = "", ""
        self._focus = (pkg, act)
        self._focus_at = now
        return self._focus

    def current_package(self) -> str:
        return self._focus_pair()[0]

    def current_activity(self) -> str:
        return self._focus_pair()[1]

    def pid_of(self, package: str) -> Optional[int]:
        out = self.adb.shell("pidof", package).strip()
        if out.split() and out.split()[0].isdigit():
            return int(out.split()[0])
        out = self.adb.shell("ps", "-A")
        for line in out.splitlines():
            if line.strip().endswith(package) or f" {package}" in line:
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1])
        return None

    def launch(self, package: str, activity: Optional[str] = None) -> None:
        if activity:
            component = activity if "/" in activity else f"{package}/{activity}"
            self.adb.shell("am", "start", "-n", component)
        else:
            self.adb.shell(
                "monkey",
                "-p",
                package,
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            )
        self.invalidate()
        time.sleep(0.35)

    def force_stop(self, package: str) -> None:
        self.adb.shell("am", "force-stop", package)
        self.invalidate()

    def kill_monkey(self) -> int:
        killed = 0
        pids: list[str] = []
        try:
            pids = [p for p in self.adb.shell("pidof", "com.android.commands.monkey", timeout=8).split() if p.isdigit()]
        except Exception:
            pids = []
        if not pids:
            try:
                out = self.adb.shell("ps", "-A", timeout=10)
            except Exception:
                out = ""
            for line in out.splitlines():
                if "com.android.commands.monkey" in line or re.search(r"\bmonkey\b", line):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        pids.append(parts[1])
                    elif parts and parts[0].isdigit():
                        pids.append(parts[0])
        for pid in dict.fromkeys(pids):
            try:
                self.adb.shell("kill", "-9", pid, timeout=8)
                killed += 1
            except Exception:
                pass
        for args in (
            ("pkill", "-9", "-f", "com.android.commands.monkey"),
            ("pkill", "-9", "monkey"),
        ):
            try:
                self.adb.shell(*args, timeout=8)
            except Exception:
                pass
        return killed

    def keep_awake(self) -> None:
        try:
            self._old_timeout = self.adb.shell("settings", "get", "system", "screen_off_timeout").strip()
        except Exception:
            self._old_timeout = ""
        try:
            self._old_stay_on = self.adb.shell("settings", "get", "global", "stay_on_while_plugged_in").strip()
        except Exception:
            self._old_stay_on = ""
        try:
            self._old_policy = self.adb.shell("settings", "get", "global", "policy_control").strip()
        except Exception:
            self._old_policy = ""
        self.adb.shell("input", "keyevent", "224")  # WAKEUP
        self.adb.shell("wm", "dismiss-keyguard")
        self.adb.shell("svc", "power", "stayon", "true")
        self.adb.shell("settings", "put", "system", "screen_off_timeout", "2147483647")
        self.adb.shell("settings", "put", "global", "stay_on_while_plugged_in", "7")
        # 藏掉状态栏/导航栏，随机点击才不会点到 Home 回桌面
        self.adb.shell("settings", "put", "global", "policy_control", "immersive.full=*")

    def poke_awake(self) -> None:
        self.adb.shell("input", "keyevent", "224")

    def refresh_awake(self) -> None:
        self.adb.shell("svc", "power", "stayon", "true")
        self.adb.shell("settings", "put", "system", "screen_off_timeout", "2147483647")
        self.adb.shell("settings", "put", "global", "stay_on_while_plugged_in", "7")
        self.adb.shell("settings", "put", "global", "policy_control", "immersive.full=*")
        self.poke_awake()

    def restore_awake(self) -> None:
        self.adb.shell("svc", "power", "stayon", "false")
        if self._old_timeout and self._old_timeout.lstrip("-").isdigit():
            self.adb.shell("settings", "put", "system", "screen_off_timeout", self._old_timeout)
        if self._old_stay_on and self._old_stay_on.lstrip("-").isdigit():
            self.adb.shell("settings", "put", "global", "stay_on_while_plugged_in", self._old_stay_on)
        if not self._old_policy or self._old_policy in {"null", "none"}:
            self.adb.shell("settings", "delete", "global", "policy_control")
        else:
            self.adb.shell("settings", "put", "global", "policy_control", self._old_policy)

    def grant(self, package: str, permission: str) -> None:
        self.adb.run("shell", "pm", "grant", package, permission)

    def appops(self, package: str, op: str, mode: str = "allow") -> None:
        self.adb.shell("appops", "set", package, op, mode)

    def back(self, times: int = 1) -> None:
        for _ in range(max(1, times)):
            self.adb.shell("input", "keyevent", "4")
            time.sleep(0.04)
        self.invalidate()

    def menu(self) -> None:
        self.adb.shell("input", "keyevent", "82")
        self.invalidate()

    def tap(self, x: int, y: int) -> None:
        self.adb.shell("input", "tap", str(x), str(y))
        self.invalidate()

    def long_press(self, x: int, y: int, ms: int = 450) -> None:
        self.adb.shell("input", "swipe", str(x), str(y), str(x), str(y), str(ms))
        self.invalidate()

    def swipe(self, direction: str, duration_ms: int = 300) -> None:
        size = self.window_size()
        w, h = size
        cx, cy = w // 2, h // 2
        span_x, span_y = int(w * 0.35), int(h * 0.35)
        mapping = {
            "left": (cx + span_x, cy, cx - span_x, cy),
            "right": (cx - span_x, cy, cx + span_x, cy),
            "up": (cx, cy + span_y, cx, cy - span_y),
            "down": (cx, cy - span_y, cx, cy + span_y),
        }
        x1, y1, x2, y2 = mapping.get(direction, mapping["up"])
        self.adb.shell("input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms))
        self.invalidate()

    def swipe_in(self, bounds: tuple[int, int, int, int], direction: str, duration_ms: int = 280) -> None:
        x1, y1, x2, y2 = bounds
        w, h = self.window_size()
        pad_x = max(int(w * 0.12), 48)
        pad_y = max(int(h * 0.10), 48)
        left, right = max(x1, pad_x), min(x2, w - pad_x)
        top, bottom = max(y1, pad_y), min(y2, h - pad_y)
        if right - left < 80 or bottom - top < 80:
            self.swipe(direction, duration_ms)
            return
        cx, cy = (left + right) // 2, (top + bottom) // 2
        sx, sy = int((right - left) * 0.38), int((bottom - top) * 0.38)
        mapping = {
            "left": (cx + sx, cy, cx - sx, cy),
            "right": (cx - sx, cy, cx + sx, cy),
            "up": (cx, cy + sy, cx, cy - sy),
            "down": (cx, cy - sy, cx, cy + sy),
        }
        a, b, c, d = mapping.get(direction, mapping["up"])
        self.adb.shell("input", "swipe", str(a), str(b), str(c), str(d), str(duration_ms))
        self.invalidate()

    def double_tap(self, x: int, y: int) -> None:
        self.tap(x, y)
        time.sleep(0.08)
        self.tap(x, y)

    def window_size(self) -> tuple[int, int]:
        if self._size:
            return self._size
        out = self.adb.shell("wm", "size")
        m = re.search(r"(\d+)x(\d+)", out)
        if m:
            self._size = (int(m.group(1)), int(m.group(2)))
            return self._size
        return 1080, 1920

    def bring_to_front(self, package: str, activity: Optional[str] = None) -> None:
        if activity:
            component = activity if "/" in activity else f"{package}/{activity}"
            self.adb.shell("am", "start", "--activity-single-top", "-n", component)
            self.invalidate()
            time.sleep(0.25)
            if self.current_package() == package:
                return
        self.launch(package, activity)

    def safe_back(self, package: str) -> bool:
        before = self.current_package()
        if before and before != package:
            return False
        self.back(1)
        time.sleep(0.12)
        after = self.current_package()
        if after and after != package:
            self.bring_to_front(package)
            return False
        return True

    def type_text(self, text: str) -> None:
        escaped = text.replace(" ", "%s").replace("'", "")
        self.adb.shell("input", "text", escaped)

    def pull_text(self, remote: str, dest: Path, timeout: int = 20) -> bool:
        try:
            text = self.adb.shell("cat", remote, timeout=timeout)
        except Exception:
            return False
        if not text or len(text.strip()) < 8:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8", errors="replace")
        return True

    def collect_anr_files(self, dest_dir: Path, limit: int = 4) -> list[Path]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        try:
            listing = self.adb.shell("ls", "-t", "/data/anr", timeout=15)
        except Exception:
            listing = ""
        names = [n.strip() for n in listing.replace("\t", "\n").split() if n.strip() and n not in {".", ".."}]
        for name in names[: max(1, limit)]:
            dest = dest_dir / name
            if self.pull_text(f"/data/anr/{name}", dest):
                saved.append(dest)
        if not saved:
            traces = dest_dir / "traces.txt"
            if self.pull_text("/data/anr/traces.txt", traces):
                saved.append(traces)
        return saved

    def collect_dropbox(self, dest_dir: Path, package: str, tags: list[str]) -> list[Path]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        for tag in tags:
            try:
                out = self.adb.shell("dumpsys", "dropbox", "--print", tag, timeout=35)
            except Exception:
                continue
            chunks = re.split(r"(?m)^======= ", out)
            picked = ""
            for chunk in reversed(chunks):
                if package and package in chunk:
                    picked = chunk[-160000:]
                    break
            if not picked:
                continue
            path = dest_dir / f"dropbox_{tag}.txt"
            path.write_text("======= " + picked, encoding="utf-8", errors="replace")
            saved.append(path)
        return saved

    def collect_tombstones(self, dest_dir: Path, limit: int = 2) -> list[Path]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        try:
            listing = self.adb.shell("ls", "-t", "/data/tombstones", timeout=15)
        except Exception:
            listing = ""
        names = [n.strip() for n in listing.replace("\t", "\n").split() if n.strip().startswith("tombstone")]
        for name in names[: max(1, limit)]:
            dest = dest_dir / name
            if self.pull_text(f"/data/tombstones/{name}", dest, timeout=25):
                saved.append(dest)
        return saved

    def screenshot(self, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = self.adb.bytes_out("exec-out", "screencap", "-p")
        if data.startswith(b"\x89PNG\r\n"):
            data = data.replace(b"\r\n", b"\n")
        dest.write_bytes(data)

    def dump_xml(self, force: bool = False) -> str:
        now = time.time()
        if not force and self._xml and now - self._xml_at < 0.35:
            return self._xml
        xml = ""
        u2dev = self.u2()
        if u2dev is not None:
            try:
                xml = u2dev.dump_hierarchy()
            except Exception as exc:
                self._say(f"dump_hierarchy 失败：{exc}")
        if not xml:
            remote = "/sdcard/window_dump.xml"
            self.adb.shell("uiautomator", "dump", remote)
            xml = self.adb.shell("cat", remote)
        self._xml = xml
        self._xml_at = time.time()
        return xml

    def dump_nodes(self, force: bool = False) -> list[UiNode]:
        return parse_hierarchy(self.dump_xml(force=force))

    def snapshot(self, package: str) -> tuple[str, list[UiNode]]:
        raw = self.dump_nodes()
        sw, sh = self.window_size()
        nodes = [
            n for n in raw
            if n.enabled and _is_app_target(n, package, sw, sh)
        ]
        labels = sorted({n.stable_key for n in nodes})[:80]
        state = f"{self.current_activity()}::{'|'.join(labels)}"
        return state, nodes

    def fingerprint(self, package: str) -> str:
        return self.snapshot(package)[0]

    def click_text(self, text: str, timeout: float = 1.6) -> bool:
        return self._click_selector(text=text, timeout=timeout)

    def click_id(self, resource_id: str, timeout: float = 1.6) -> bool:
        return self._click_selector(rid=resource_id, timeout=timeout)

    def click_desc(self, desc: str, timeout: float = 1.6) -> bool:
        return self._click_selector(desc=desc, timeout=timeout)

    def has_text(self, text: str) -> bool:
        xml = self.dump_xml()
        return text in xml

    def has_id(self, resource_id: str) -> bool:
        return any(
            n.short_id == resource_id or n.rid.endswith("/" + resource_id)
            for n in self.dump_nodes()
        )

    def click_contains(self, text: str, timeout: float = 1.6) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            u2dev = self._u2 if self._u2_tried else self.u2()
            if u2dev is not None:
                try:
                    if u2dev(textContains=text).exists:
                        u2dev(textContains=text).click()
                        self.invalidate()
                        return True
                except Exception:
                    pass
            for node in self.dump_nodes():
                if text in (node.text or "") or text in (node.desc or ""):
                    self.tap(node.cx, node.cy)
                    return True
            time.sleep(0.08)
        return False

    def long_click_text(self, text: str, timeout: float = 1.6) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for node in self.dump_nodes():
                if node.text == text or text in (node.text or ""):
                    self.long_press(node.cx, node.cy)
                    self.invalidate()
                    return True
            time.sleep(0.08)
        return False

    def set_text(self, text: str) -> bool:
        u2dev = self._u2 if self._u2_tried else self.u2()
        if u2dev is not None:
            try:
                box = u2dev(className="android.widget.EditText")
                if box.exists:
                    box.set_text(text)
                    return True
            except Exception:
                pass
        for node in self.dump_nodes():
            if node.editable:
                self.tap(node.cx, node.cy)
                time.sleep(0.2)
                for _ in range(48):
                    self.adb.shell("input", "keyevent", "67")
                self.type_text(text)
                return True
        return False

    def _click_selector(
        self,
        text: Optional[str] = None,
        rid: Optional[str] = None,
        desc: Optional[str] = None,
        timeout: float = 1.6,
    ) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            u2dev = self._u2 if self._u2_tried else self.u2()
            if u2dev is not None:
                try:
                    kwargs = {}
                    if text:
                        kwargs["text"] = text
                    if desc:
                        kwargs["description"] = desc
                    if rid:
                        kwargs["resourceId"] = rid if ":" in rid else f"{self.current_package()}:id/{rid}"
                        try:
                            if u2dev(**kwargs).exists:
                                u2dev(**kwargs).click()
                                self.invalidate()
                                return True
                        except Exception:
                            kwargs["resourceId"] = rid
                    if u2dev(**kwargs).exists:
                        u2dev(**kwargs).click()
                        self.invalidate()
                        return True
                except Exception:
                    pass
            for node in self.dump_nodes():
                if text and node.text == text:
                    self.tap(node.cx, node.cy)
                    return True
                if desc and node.desc == desc:
                    self.tap(node.cx, node.cy)
                    return True
                if rid and (node.rid == rid or node.short_id == rid or node.rid.endswith("/" + rid)):
                    self.tap(node.cx, node.cy)
                    return True
            time.sleep(0.08)
        return False

    def click_node(self, node: UiNode) -> None:
        self.tap(node.cx, node.cy)


def list_third_party_apps(adb: Adb) -> list[dict]:
    out = adb.shell("pm", "list", "packages", "-3")
    packages = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            packages.append(line.split(":", 1)[1])
    labels = _bulk_labels(adb)
    yaml_names = _yaml_names()
    apps = []
    for pkg in sorted(packages):
        apps.append({"package": pkg, "label": yaml_names.get(pkg) or labels.get(pkg) or pkg})
    return apps


def _yaml_names() -> dict[str, str]:
    names = {}
    apps_dir = Path(__file__).resolve().parent / "apps"
    if not apps_dir.exists():
        return names
    try:
        import yaml
    except ImportError:
        return names
    for path in apps_dir.glob("*.yaml"):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        pkg = data.get("package") or path.stem
        if data.get("name"):
            names[pkg] = data["name"]
    return names


def _bulk_labels(adb: Adb) -> dict[str, str]:
    labels: dict[str, str] = {}
    try:
        dump = adb.shell("dumpsys", "package", timeout=20)
    except Exception:
        return labels
    current = ""
    for line in dump.splitlines():
        m = re.search(r"Package \[([^\]]+)\]", line)
        if m:
            current = m.group(1)
            continue
        if current and "applicationLabel=" in line:
            labels[current] = line.split("applicationLabel=", 1)[1].strip().strip('"')
            current = ""
    return labels
