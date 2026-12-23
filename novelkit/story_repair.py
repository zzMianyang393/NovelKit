"""Preview or quarantine a version of a causal event; never edit manuscript text."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .db import DB
from .story_state import StoryError, preview_quarantine, quarantine_event, repair_status


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--project", required=True)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    preview = sub.add_parser("preview")
    preview.add_argument("--event", required=True)
    quarantine = sub.add_parser("quarantine")
    quarantine.add_argument("--event", required=True)
    quarantine.add_argument("--version", required=True)
    quarantine.add_argument("--reason", required=True)
    args = ap.parse_args(argv)
    if not args.db.is_file():
        ap.error("数据库文件不存在")
    db = DB(args.db, readonly=args.command != "quarantine")
    try:
        project = db.project(args.project)
        if project is None:
            raise StoryError("项目不存在")
        pid = project["id"]
        if args.command == "status":
            result = repair_status(db, pid)
        elif args.command == "preview":
            result = preview_quarantine(db, pid, args.event)
        else:
            result = quarantine_event(db, pid, args.event, args.version, args.reason)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except StoryError as e:
        print(f"[停止] {e}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
