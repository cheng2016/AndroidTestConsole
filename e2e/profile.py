# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import yaml


APPS_DIR = Path(__file__).resolve().parent / "apps"


def profile_path(package: str) -> Path:
    safe = package.strip() or "unknown"
    return APPS_DIR / f"{safe}.yaml"


def empty_profile(package: str, label: str = "") -> dict[str, Any]:
    return {
        "package": package,
        "name": label or package,
        "launch": "",
        "permissions": {"grant": [], "appops": []},
        "skip_texts": ["删除", "确定删除", "移动到", "卸载", "格式化", "恢复出厂", "清空数据", "同意付款"],
        "features": [],
        "run_checklist": True,
    }


def load_profile(package: str) -> dict[str, Any]:
    path = profile_path(package)
    if not path.exists():
        return empty_profile(package)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    base = empty_profile(package, data.get("name") or "")
    base.update({k: v for k, v in data.items() if v is not None})
    perms = data.get("permissions") or {}
    base["permissions"] = {
        "grant": list(perms.get("grant") or []),
        "appops": list(perms.get("appops") or []),
    }
    base["features"] = normalize_features(data.get("features") or [])
    base["skip_texts"] = list(data.get("skip_texts") or base["skip_texts"])
    return base


def save_profile(package: str, data: dict[str, Any]) -> dict[str, Any]:
    APPS_DIR.mkdir(parents=True, exist_ok=True)
    profile = empty_profile(package, data.get("name") or "")
    profile.update({k: v for k, v in data.items() if k in profile or k in ("launch", "features", "run_checklist")})
    profile["package"] = package
    profile["features"] = normalize_features(data.get("features") or [])
    profile["permissions"] = {
        "grant": list((data.get("permissions") or {}).get("grant") or []),
        "appops": list((data.get("permissions") or {}).get("appops") or []),
    }
    compact = {
        "package": profile["package"],
        "name": profile.get("name") or package,
        "launch": profile.get("launch") or "",
        "permissions": profile["permissions"],
        "skip_texts": profile.get("skip_texts") or [],
        "run_checklist": bool(profile.get("run_checklist", True)),
        "features": compact_features(profile["features"]),
    }
    profile_path(package).write_text(
        yaml.safe_dump(compact, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return load_profile(package)


def normalize_features(features: list) -> list[dict[str, Any]]:
    result = []
    for feat in features or []:
        if not isinstance(feat, dict):
            continue
        steps = []
        for step in feat.get("steps") or []:
            ns = normalize_step(step)
            if ns:
                steps.append(ns)
        result.append({"name": feat.get("name") or "未命名", "steps": steps})
    return result


def compact_features(features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for feat in features:
        steps = []
        for step in feat.get("steps") or []:
            op = step.get("op")
            value = step.get("value")
            if not op:
                continue
            if value is None or value == "":
                steps.append({op: True})
            else:
                steps.append({op: value})
        out.append({"name": feat.get("name") or "未命名", "steps": steps})
    return out


def normalize_step(step: Any) -> Optional[dict[str, Any]]:
    if not isinstance(step, dict):
        return None
    if "op" in step:
        return {"op": str(step["op"]), "value": step.get("value")}
    if len(step) == 1:
        op, value = next(iter(step.items()))
        return {"op": str(op), "value": value}
    return None
