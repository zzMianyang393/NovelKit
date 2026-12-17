"""Install the repository's portable NovelKit skill without silently replacing local edits."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

CLIENT_DIRS = {"codex": ".agents", "workbuddy": ".workbuddy"}
SOURCE = Path(__file__).resolve().parent.parent / "skills" / "novel-studio" / "SKILL.md"


def install(root, client, *, apply=False, replace=False, source=None):
    if replace and not apply:
        raise ValueError("--replace 需要 --apply")
    if client not in CLIENT_DIRS:
        raise ValueError("未知客户端")
    root = Path(root).resolve()
    if not (root / "novelkit").is_dir() or not (root / "AGENTS.md").is_file():
        raise ValueError("请指定 NovelKit 仓库根目录")
    content = Path(source or SOURCE).read_bytes()
    target = root / CLIENT_DIRS[client] / "skills" / "novel-studio" / "SKILL.md"
    backup = target.with_name("SKILL.md.pre-v2.bak")
    # Avoid following symlinks outside the repository on installation.
    if not target.resolve().is_relative_to(root) or target.is_symlink() or backup.is_symlink():
        raise ValueError("技能路径不能指向仓库外或符号链接")
    if target.exists():
        if target.read_bytes() == content:
            return {"status": "current", "path": str(target)}
        if not replace:
            return {"status": "conflict", "path": str(target), "reason": "已有不同内容；检查后可显式 --apply --replace"}
        if backup.exists():
            raise ValueError("备份已存在，请先人工检查，不覆盖旧备份")
    if not apply:
        return {"status": "would_install", "path": str(target)}
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        with backup.open("xb") as f:
            f.write(target.read_bytes())
        target.write_bytes(content)
        return {"status": "replaced", "path": str(target), "backup": str(backup)}
    with target.open("xb") as f:
        f.write(content)
    return {"status": "installed", "path": str(target)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--client", choices=tuple(CLIENT_DIRS), required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--replace", action="store_true")
    args = ap.parse_args(argv)
    try:
        result = install(args.root, args.client, apply=args.apply, replace=args.replace)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] == "conflict")
    except (OSError, ValueError) as e:
        print(json.dumps({"status": "blocked", "error": str(e)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
