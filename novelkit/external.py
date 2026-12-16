"""Offline request/response bridge for the real V2 pipeline (no API key)."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

from . import pipeline
from .config import active_slug, load_config, path_of
from .db import DB
from .llm import BaseLLM, LLMError
from .workflow import digest


class PendingExternal(Exception):
    def __init__(self, request, response):
        self.request, self.response = request, response
        super().__init__(f"等待外部模型响应：{request}")


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise LLMError(f"无效交换文件 {path.name}：{e}") from e


class ExternalLLM(BaseLLM):
    # Summary generation is explicitly mechanical for the external bridge.
    offline_summary = True
    extract_temperature = 0.25

    def __init__(self, root, namespace, session="default", routes=None):
        if not session.strip() or len(session) > 100:
            raise ValueError("session 须为1至100字符")
        self.root = Path(root) / digest([namespace, session])[:24]
        self.routes = routes or {}
        if not isinstance(self.routes, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() or len(v) > 100 for k, v in self.routes.items()):
            raise ValueError("external_models 须为任务名到模型标签的映射")
        self.name = "external:" + digest([namespace, session, self.routes])[:24]
        self.chapter = 0

    def chat(self, messages, model=None, temperature=None, max_tokens=None, stream=False, json_mode=False, task=""):
        if self.chapter < 1:
            raise LLMError("外部模型调用缺少章节作用域")
        label = self.routes.get(task, self.routes.get("default", "external"))
        request = {"protocol": 1, "scope": self.name, "chapter": self.chapter, "task": task, "model_label": label,
                   "json_mode": bool(json_mode), "messages": messages}
        rid = digest(request)
        request["request_id"] = rid
        folder = self.root / f"ch{self.chapter:06d}"
        req, res = folder / (rid + ".request.json"), folder / (rid + ".response.json")
        if req.exists():
            if read_json(req) != request:
                raise LLMError("请求文件已变更，不接受旧响应")
        else:
            write_json(req, request)
        if not res.exists():
            raise PendingExternal(req, res)
        reply = read_json(res)
        if not isinstance(reply, dict) or reply.get("request_id") != rid:
            raise LLMError("响应 request_id 与当前请求不一致")
        content = reply.get("content")
        if json_mode and isinstance(content, (dict, list)):
            content = json.dumps(content, ensure_ascii=False)
        if not isinstance(content, str) or not content.strip():
            raise LLMError("外部模型响应缺少有效 content")
        return content


def configure(cfg):
    writing = cfg.setdefault("writing", {})
    for key in ("creative_v2", "checkpoint_v2", "story_state_v2", "arc_review_v2", "creative_replan_v2", "dynamic_outline_v2", "expectation_ledger_v2", "failure_reflection_v2"):
        writing.setdefault(key, True)
    if not writing["creative_v2"]:
        raise ValueError("外部V2代跑不能关闭 creative_v2")
    return cfg


def advance(db, pid, project, cfg, llm, target):
    """Drive the same pipeline until a request is missing, a gate fails, or target completes."""
    if target < 1:
        raise ValueError("目标章节须为正整数")
    for no in range(pipeline.next_chapter_no(db, pid), target + 1):
        llm.chapter = no
        result = pipeline.run_chapter(db, pid, project, cfg, llm, no, stream=False)
        if result.get("extract_failed"):
            raise pipeline.PipelineError(f"第{no}章记忆抽取未通过：{result.get('error', '')}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default="")
    ap.add_argument("--db", type=Path)
    ap.add_argument("--exchange", type=Path)
    ap.add_argument("--session", default="default")
    ap.add_argument("--to", type=int, required=True)
    args = ap.parse_args(argv)
    db = None
    try:
        cfg = configure(load_config())
        db_path = (args.db or path_of(cfg, "db")).resolve()
        db = DB(db_path)
        project = db.project(active_slug(cfg, args.project))
        if project is None:
            raise ValueError("项目不存在，请指定 --project")
        llm = ExternalLLM(args.exchange or db_path.parent / "external", [str(db_path), project["slug"]], args.session, cfg["writing"].get("external_models"))
        advance(db, project["id"], dict(project), cfg, llm, args.to)
        print(json.dumps({"status": "complete", "target": args.to}, ensure_ascii=False))
        return 0
    except PendingExternal as e:
        print(json.dumps({"status": "waiting", "request": str(e.request), "response": str(e.response)}, ensure_ascii=False))
        return 75
    except (LLMError, pipeline.PipelineError, ValueError, OSError, RuntimeError) as e:
        print(json.dumps({"status": "blocked", "error": str(e)}, ensure_ascii=False))
        return 1
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())
