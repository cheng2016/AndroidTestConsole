# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


CATEGORIES = [
    ("crash", "崩溃"),
    ("anr", "ANR"),
    ("process", "进程被杀"),
    ("ui", "界面异常"),
    ("open", "打开失败"),
    ("permission", "权限"),
    ("skip", "未覆盖"),
]

MODE_LABEL = {
    "full": "全场景",
    "monkey": "Monkey",
    "hybrid": "交叉",
}


class Reporter:
    def __init__(self, reports_root: Path, package: str, mode: str, run_id: str):
        self.package = package
        self.mode = mode
        self.run_id = run_id
        self.app_dir = reports_root / package
        self.run_dir = self.app_dir / run_id
        self.shots = self.run_dir / "screenshots"
        self.events = self.run_dir / "events"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.shots.mkdir(parents=True, exist_ok=True)
        self.events.mkdir(parents=True, exist_ok=True)
        self.issues: list[dict[str, Any]] = []
        self.steps: list[str] = []
        self.coverage: dict[str, Any] = {
            "mode": mode,
            "activities": [],
            "states": 0,
            "clicked": 0,
            "swiped": 0,
            "long_pressed": 0,
            "typed": 0,
            "chains": 0,
            "skipped": 0,
            "monkey_events": 0,
            "features_ok": 0,
            "features_fail": 0,
            "features_skip": 0,
        }
        self._shot_i = 0

    def log_step(self, message: str) -> None:
        self.steps.append(message)

    def next_shot_path(self, tag: str = "issue") -> Path:
        self._shot_i += 1
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in tag)[:40]
        return self.shots / f"{self._shot_i:03d}_{safe}.png"

    def add_issue(
        self,
        kind: str,
        title: str,
        fingerprint: str,
        *,
        activity: str = "",
        detail: str = "",
        stack: str = "",
        screenshot: Optional[Path] = None,
        source: str = "",
        files: Optional[list[dict[str, str]]] = None,
        persist: bool = False,
    ) -> None:
        rel = ""
        if screenshot and screenshot.exists():
            try:
                rel = str(screenshot.relative_to(self.app_dir)).replace("\\", "/")
            except ValueError:
                rel = str(screenshot)
        for existing in self.issues:
            if existing["fingerprint"] == fingerprint:
                existing["count"] = int(existing.get("count", 1)) + 1
                existing["time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if screenshot:
                    existing["screenshot"] = rel
                if stack:
                    existing["stack"] = stack
                if files:
                    existing["files"] = files
                if persist or kind in {"crash", "anr"}:
                    self._merge_bugs()
                return
        self.issues.append(
            {
                "kind": kind,
                "title": title,
                "fingerprint": fingerprint,
                "activity": activity,
                "detail": detail,
                "stack": stack,
                "screenshot": rel,
                "files": files or [],
                "source": source or MODE_LABEL.get(self.mode, self.mode),
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "steps": list(self.steps[-12:]),
                "count": 1,
            }
        )
        if persist or kind in {"crash", "anr"}:
            self._merge_bugs()

    def save_event_bundle(
        self,
        kind: str,
        fingerprint: str,
        *,
        stack: str = "",
        logcat_tail: str = "",
        extra_files: Optional[list[Path]] = None,
    ) -> list[dict[str, str]]:
        stamp = datetime.now().strftime("%H%M%S")
        folder = self.events / f"{kind}_{stamp}_{fingerprint}"
        folder.mkdir(parents=True, exist_ok=True)
        saved: list[dict[str, str]] = []
        primary_name = "anr_log.txt" if kind == "anr" else "crash_log.txt"
        body = (stack or "").strip()
        if logcat_tail:
            body = (body + "\n\n----- logcat tail -----\n" + logcat_tail).strip()
        if not body:
            body = f"（未截到完整堆栈，见同目录其它文件）\nkind={kind}\nfingerprint={fingerprint}\n"
        primary = folder / primary_name
        primary.write_text(body, encoding="utf-8", errors="replace")
        saved.append(self._rel_file(primary, primary_name))
        log_path = folder / "logcat.txt"
        log_path.write_text(logcat_tail or body, encoding="utf-8", errors="replace")
        saved.append(self._rel_file(log_path, "logcat.txt"))
        meta = folder / "meta.txt"
        meta.write_text(
            f"package={self.package}\nkind={kind}\nfingerprint={fingerprint}\ntime={datetime.now()}\nrun={self.run_id}\n",
            encoding="utf-8",
        )
        saved.append(self._rel_file(meta, "meta.txt"))
        for path in extra_files or []:
            if path and path.exists():
                dest = folder / path.name
                if path.resolve() != dest.resolve():
                    dest.write_bytes(path.read_bytes())
                saved.append(self._rel_file(dest, path.name))
        return saved

    def _rel_file(self, path: Path, name: str) -> dict[str, str]:
        try:
            rel = str(path.relative_to(self.app_dir)).replace("\\", "/")
        except ValueError:
            rel = str(path)
        return {"name": name, "path": rel}

    def note_activity(self, activity: str) -> None:
        if activity and activity not in self.coverage["activities"]:
            self.coverage["activities"].append(activity)

    def finalize(self, summary: str = "") -> None:
        self.coverage["states"] = max(self.coverage["states"], len(self.coverage["activities"]))
        payload = {
            "package": self.package,
            "mode": self.mode,
            "run_id": self.run_id,
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "summary": summary,
            "coverage": self.coverage,
            "issues": self.issues,
            "steps": self.steps[-200:],
        }
        (self.run_dir / "report.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (self.run_dir / "coverage.json").write_text(
            json.dumps(self.coverage, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        md = self._run_markdown(payload)
        (self.run_dir / "report.md").write_text(md, encoding="utf-8")
        (self.app_dir / "latest.md").write_text(md, encoding="utf-8")
        self._merge_bugs()

    def _run_markdown(self, payload: dict[str, Any]) -> str:
        cov = payload["coverage"]
        lines = [
            f"# {self.package} 测试报告",
            "",
            f"- 模式：{MODE_LABEL.get(self.mode, self.mode)}",
            f"- 时间：{payload['time']}",
            f"- 运行目录：`{self.run_id}`",
            f"- 界面：{len(cov.get('activities') or [])}  点击：{cov.get('clicked', 0)}  长按：{cov.get('long_pressed', 0)}  滑动：{cov.get('swiped', 0)}  输入：{cov.get('typed', 0)}  操作链：{cov.get('chains', 0)}  跳过：{cov.get('skipped', 0)}  Monkey事件：{cov.get('monkey_events', 0)}",
            f"- 清单：通过 {cov.get('features_ok', 0)} / 失败 {cov.get('features_fail', 0)} / 跳过 {cov.get('features_skip', 0)}",
            "",
            "## 问题",
            "",
        ]
        if not self.issues:
            lines.append("本次未记录崩溃或断言失败。")
        for issue in self.issues:
            lines += [
                f"### {issue['title']}",
                f"- 类别：{issue['kind']}  来源：{issue['source']}",
                f"- Activity：`{issue.get('activity') or '-'}`",
                f"- 指纹：`{issue['fingerprint']}`",
            ]
            if issue.get("screenshot"):
                lines.append(f"- 截图：`{issue['screenshot']}`")
            if issue.get("files"):
                lines.append("- 文件：")
                for item in issue["files"]:
                    lines.append(f"  - `{item.get('path') or item.get('name')}`")
            if issue.get("detail"):
                lines.append(f"- 说明：{issue['detail']}")
            if issue.get("steps"):
                lines.append("- 最近步骤：")
                for step in issue["steps"]:
                    lines.append(f"  - {step}")
            if issue.get("stack"):
                lines += ["", "```", issue["stack"][:2500], "```"]
            lines.append("")
        if cov.get("activities"):
            lines += ["## 到过的界面", ""]
            for act in cov["activities"]:
                lines.append(f"- `{act}`")
            lines.append("")
        return "\n".join(lines) + "\n"

    def _merge_bugs(self) -> None:
        store_path = self.app_dir / "bugs.json"
        if store_path.exists():
            try:
                store = json.loads(store_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                store = {"package": self.package, "issues": []}
        else:
            store = {"package": self.package, "issues": []}
        by_fp = {item["fingerprint"]: item for item in store.get("issues", [])}
        for issue in self.issues:
            if issue["kind"] == "skip":
                continue
            existing = by_fp.get(issue["fingerprint"])
            if existing:
                existing["count"] = int(existing.get("count", 1)) + 1
                existing["last"] = issue["time"]
                existing["source"] = issue["source"]
                existing["activity"] = issue.get("activity") or existing.get("activity")
                existing["screenshot"] = issue.get("screenshot") or existing.get("screenshot")
                existing["stack"] = issue.get("stack") or existing.get("stack")
                existing["detail"] = issue.get("detail") or existing.get("detail")
                existing["files"] = issue.get("files") or existing.get("files") or []
            else:
                saved = dict(issue)
                saved["count"] = 1
                saved["first"] = issue["time"]
                saved["last"] = issue["time"]
                by_fp[issue["fingerprint"]] = saved
        store["issues"] = list(by_fp.values())
        store_path.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
        (self.app_dir / "bugs.md").write_text(self._bugs_markdown(store), encoding="utf-8")

    def _bugs_markdown(self, store: dict[str, Any]) -> str:
        lines = [f"# {self.package} 问题总账", ""]
        grouped: dict[str, list] = {key: [] for key, _ in CATEGORIES}
        for issue in store.get("issues", []):
            grouped.setdefault(issue.get("kind", "ui"), []).append(issue)
        for key, title in CATEGORIES:
            lines += [f"## {title}", ""]
            items = grouped.get(key) or []
            if not items:
                lines.append("（无）")
                lines.append("")
                continue
            items = sorted(items, key=lambda x: x.get("last") or "", reverse=True)
            for issue in items:
                lines += [
                    f"### {issue.get('title')}",
                    f"- 次数：{issue.get('count', 1)}  最近：{issue.get('last', '')}  模式：{issue.get('source', '')}",
                    f"- Activity：`{issue.get('activity') or '-'}`  指纹：`{issue.get('fingerprint')}`",
                ]
                if issue.get("screenshot"):
                    lines.append(f"- 截图：`{issue['screenshot']}`")
                if issue.get("files"):
                    lines.append("- 文件：")
                    for item in issue["files"]:
                        lines.append(f"  - `{item.get('path') or item.get('name')}`")
                if issue.get("detail"):
                    lines.append(f"- 说明：{issue['detail']}")
                if issue.get("steps"):
                    lines.append("- 复现步骤：")
                    for step in issue["steps"]:
                        lines.append(f"  - {step}")
                if issue.get("stack"):
                    lines += ["", "```", str(issue["stack"])[:2500], "```"]
                lines.append("")
        return "\n".join(lines) + "\n"


def load_bugs(app_dir: Path) -> dict[str, Any]:
    path = app_dir / "bugs.json"
    if not path.exists():
        return {"package": app_dir.name, "issues": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"package": app_dir.name, "issues": []}


def load_latest(app_dir: Path) -> str:
    path = app_dir / "latest.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return ""
