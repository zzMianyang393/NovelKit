"""Local model call telemetry; never estimate missing provider usage."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import load_config, path_of
from .db import now


def log_path(cfg):
    value = cfg.get("llm", {}).get("usage_log", True)
    if value is False:
        return None
    if value is True or value is None:
        return path_of(cfg, "db").parent / "model_usage.jsonl"
    if not isinstance(value, str) or not value.strip():
        raise ValueError("llm.usage_log 必须为布尔值或路径")
    p = Path(value).expanduser()
    return p if p.is_absolute() else path_of(cfg, "db").parent / p


def reported_usage(usage):
    if not isinstance(usage, dict):
        return None
    out = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens") if type(usage.get(k)) is int and usage[k] >= 0}
    return out or None


def record(path, task, model, status, elapsed, usage, *, provider=""):
    if path is None:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"at": now(), "task": task, "model": model, "status": status,
             "seconds": round(elapsed, 3), "usage": reported_usage(usage)}
    if provider:
        entry["provider"] = provider
    # Single append; no prompt, response, URL, key or exception message is stored.
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def summarize(path):
    out = {"calls": 0, "missing_usage": 0, "bad_lines": 0, "groups": {}}
    if path is None or not Path(path).exists():
        return out
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
                task, model, status = row["task"], row["model"], row["status"]
                if not all(isinstance(v, str) for v in (task, model, status)):
                    raise ValueError("invalid group")
                provider = row.get("provider", "")
                if not isinstance(provider, str):
                    raise ValueError("invalid provider")
                model = f"{provider}:{model}" if provider else model
                usage = reported_usage(row.get("usage"))
            except (TypeError, ValueError, KeyError):
                out["bad_lines"] += 1
                continue
            out["calls"] += 1
            if usage is None:
                out["missing_usage"] += 1
            group = out["groups"].setdefault(model, {}).setdefault(task, {"calls": 0, "failed": 0, "missing_usage": 0, "reported_tokens": {}})
            group["calls"] += 1
            group["failed"] += int(status != "ok")
            group["missing_usage"] += int(usage is None)
            for k, v in (usage or {}).items():
                group["reported_tokens"][k] = group["reported_tokens"].get(k, 0) + v
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", type=Path)
    args = ap.parse_args(argv)
    print(json.dumps(summarize(args.file or log_path(load_config())), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
