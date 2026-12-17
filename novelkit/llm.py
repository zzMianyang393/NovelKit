"""LLM 适配层：OpenAI 兼容接口（DeepSeek / Moonshot / OpenAI / Ollama / vLLM 均可）+ 离线演示模式。"""
from __future__ import annotations

import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any

from .textutil import extract_json
from . import model_usage, provider_routes


class LLMError(RuntimeError):
    pass


class BudgetError(LLMError):
    pass


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class BaseLLM:
    name = "base"

    def chat(self, messages, model=None, temperature=None, max_tokens=None,
             stream=False, json_mode=False, task="") -> str:
        raise NotImplementedError

    def text(self, system: str, user: str, task: str = "write", stream: bool = False,
             temperature: float | None = None) -> str:
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        return self.chat(msgs, temperature=temperature, stream=stream, task=task)

    def json(self, system: str, user: str, task: str = "extract", retries: int = 2) -> Any:
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        last_err = None
        model = getattr(self, "extract_model", None) or None
        for attempt in range(retries + 1):
            raw = self.chat(msgs, model=model, temperature=self.extract_temperature,
                            json_mode=True, task=task)
            try:
                return extract_json(raw)
            except Exception as e:  # noqa: BLE001
                last_err = e
                if attempt < retries:
                    msgs = msgs + [
                        {"role": "assistant", "content": raw[:2000]},
                        {"role": "user", "content": "上一条输出不是合法 JSON。请只输出一个合法 JSON 对象，不要任何解释、不要代码块标记。"},
                    ]
        raise LLMError(f"模型未能返回合法 JSON：{last_err}")


class OpenAICompat(BaseLLM):
    def __init__(self, cfg: dict, extract_temperature: float = 0.2):
        self.cfg = cfg
        self.base_url = (cfg.get("base_url") or "").rstrip("/")
        self.api_key = cfg.get("api_key") or ""
        self.model = cfg.get("model") or "deepseek-chat"
        self.extract_model = cfg.get("extract_model") or self.model
        self.temperature = float(cfg.get("temperature", 0.9))
        self.extract_temperature = extract_temperature
        self.max_tokens = int(cfg.get("max_tokens", 8000))
        self.timeout = int(cfg.get("timeout", 300))
        self.json_mode = bool(cfg.get("json_mode", True))
        self.name = f"openai-compat:{self.model}"
        self.task_models = cfg.get("task_models", {})
        if not isinstance(self.task_models, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() for k, v in self.task_models.items()):
            raise ValueError("llm.task_models 必须为任务名到模型名的映射")
        self.routes, self.route_signature = provider_routes.resolve(cfg)
        self.usage_log = None
        self.stream_usage = bool(cfg.get("stream_usage", False))
        self._last_usage = None
        self.max_api_attempts = cfg.get("max_api_attempts", 0)
        self.max_reported_tokens = cfg.get("max_reported_tokens", 0)
        if any(type(v) is not int or v < 0 for v in (self.max_api_attempts, self.max_reported_tokens)):
            raise ValueError("API预算须为非负整数，0表示不限")
        self.api_attempts = 0
        self.reported_tokens = 0
        self.unknown_usage = 0

    def _check_budget(self):
        if self.max_api_attempts and self.api_attempts >= self.max_api_attempts:
            raise BudgetError("本次运行的API请求次数预算已耗尽")
        if self.max_reported_tokens and (self.unknown_usage or self.reported_tokens >= self.max_reported_tokens):
            raise BudgetError("本次运行的Token预算已耗尽或上次请求用量未知")

    def _account(self):
        usage = self._last_usage or {}
        total = usage.get("total_tokens")
        if total is None and "prompt_tokens" in usage and "completion_tokens" in usage:
            total = usage["prompt_tokens"] + usage["completion_tokens"]
        if total is None:
            self.unknown_usage += 1
        else:
            self.reported_tokens += total

    def _post(self, payload: dict, stream: bool, route=None):
        url = (route["base_url"] if route else self.base_url) + "/chat/completions"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        key = route["api_key"] if route else self.api_key
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=route["timeout"] if route else self.timeout)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:400]
            except Exception:
                pass
            raise LLMError(f"HTTP {e.code} {e.reason}：{body}") from e
        except urllib.error.URLError as e:
            raise LLMError(f"无法连接模型服务 {url}：{e.reason}") from e
        if stream:
            return resp
        with resp:
            obj = json.loads(resp.read().decode("utf-8"))
        self._last_usage = model_usage.reported_usage(obj.get("usage"))
        try:
            return obj["choices"][0]["message"]["content"] or ""
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"响应结构异常：{str(obj)[:300]}") from e

    def chat(self, messages, model=None, temperature=None, max_tokens=None,
             stream=False, json_mode=False, task="") -> str:
        route = self.routes.get(task)
        payload = {
            "model": route["model"] if route else self.task_models.get(task, model or self.model),
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or (route["max_tokens"] if route else self.max_tokens),
            "stream": bool(stream),
        }
        if json_mode and (route["json_mode"] if route else self.json_mode):
            payload["response_format"] = {"type": "json_object"}
        if stream and (route["stream_usage"] if route else self.stream_usage):
            payload["stream_options"] = {"include_usage": True}
        last = None
        for attempt in range(3):
            self._check_budget()
            self.api_attempts += 1
            started = time.monotonic()
            self._last_usage = None
            status = "failed"
            try:
                if route:
                    result = self._stream(payload, route) if stream else self._post(payload, False, route)
                else:
                    result = self._stream(payload) if stream else self._post(payload, False)
                status = "ok"
                return result
            except LLMError as e:
                last = e
                msg = str(e)
                # 有些网关不认 response_format，退回普通模式再试
                if "HTTP 400" in msg or "HTTP 422" in msg:
                    if payload.pop("stream_options", None) is not None:
                        continue
                    if payload.pop("response_format", None) is not None:
                        continue
                if "HTTP 4" in msg and "429" not in msg:
                    raise
                time.sleep(1.5 * (attempt + 1))
            finally:
                self._account()
                try:
                    model_usage.record(self.usage_log, task, payload["model"], status, time.monotonic() - started, self._last_usage, provider=route["alias"] if route else "")
                except OSError as e:
                    _log(f"[模型统计] 无法写入本地调用记录：{type(e).__name__}")
        raise last or LLMError("未知错误")

    def _stream(self, payload: dict, route=None) -> str:
        resp = self._post(payload, True, route) if route else self._post(payload, True)
        buf: list[str] = []
        printed = False
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                    usage = model_usage.reported_usage(obj.get("usage"))
                    if usage is not None:
                        self._last_usage = usage
                    delta = obj["choices"][0].get("delta", {})
                    piece = delta.get("content") or ""
                except Exception:
                    continue
                if piece:
                    buf.append(piece)
                    printed = True
                    sys.stdout.write(piece)
                    sys.stdout.flush()
        if printed:
            sys.stdout.write("\n")
            sys.stdout.flush()
        return "".join(buf)


class MockLLM(BaseLLM):
    """离线演示引擎：不调用任何网络，用于验证流水线、跑通数据结构。

    它会根据提示词里的大纲/人物段落拼出占位正文与结构化档案，
    这样在没有 API Key 的情况下也能验证“写→抽取→入库→检索”全链路。
    """

    name = "mock(离线演示)"
    extract_temperature = 0.2

    def __init__(self, *a, **kw):
        self.rng = random.Random(20261202)
        self.last_text = ""

    # --- 解析提示词里的线索 ---
    @staticmethod
    def _section(text: str, title: str) -> str:
        m = re.search(rf"【{title}】\s*(.*?)(?=\n【|\Z)", text, re.S)
        return (m.group(1).strip() if m else "")

    @staticmethod
    def _names(text: str) -> list[str]:
        """只认档案行的格式：`- 沈砚｜主角｜active`，避免把“目标：…”当成人名。"""
        names: list[str] = []
        for m in re.finditer(r"^[-*·•]\s*([\u4e00-\u9fff]{2,3})\s*[｜|]\s*(.*)$", text, re.M):
            n = m.group(1)
            rest = m.group(2)
            if n in {"目标", "冲突", "反转", "钩子", "埋设", "线索", "规则", "别名", "备注", "事件", "关系"}:
                continue
            if "字数" in rest or "字数" in n:
                continue
            if n not in names:
                names.append(n)
        m = re.search(r"出场人物[：:]\s*([^\n]+)", text)
        if m:
            for n in re.split(r"[、，,\s]+", m.group(1)):
                n = n.strip()
                if 2 <= len(n) <= 4 and all("\u4e00" <= c <= "\u9fff" for c in n) and n not in names:
                    names.append(n)
        return names

    def chat(self, messages, model=None, temperature=None, max_tokens=None,
             stream=False, json_mode=False, task="") -> str:
        user = "\n".join(m.get("content", "") for m in messages if m.get("role") == "user")
        system = "\n".join(m.get("content", "") for m in messages if m.get("role") == "system")
        out = self._respond(task, system, user)
        if task in {"write", "revise"}:
            self.last_text = out
        if stream:
            sys.stdout.write(out + "\n")
            sys.stdout.flush()
        return out

    # --- 生成器 ---
    def _respond(self, task: str, system: str, user: str) -> str:
        if task == "plan":
            return self._plan(user)
        if task == "extract":
            return self._extract(system + user)
        if task == "critique":
            return json.dumps({"issues": []}, ensure_ascii=False)
        if task == "ask":
            return "（离线演示模式）根据记忆库检索到的片段，此处应给出基于档案与正文的回答。"
        return self._prose(user)

    def _plan(self, user: str) -> str:
        m = re.search(r"从第\s*(\d+)\s*章开始的?\s*(\d+)\s*章", user)
        if m:
            start, n = int(m.group(1)), int(m.group(2))
        else:
            nums = re.findall(r"(\d+)\s*章", user)
            start = int(nums[0]) if nums else 1
            n = int(nums[-1]) if len(nums) > 1 else 8
            n = max(1, min(n, 40))
        titles = ["暗巷里的灯", "第七个名字", "雨夜来客", "旧账", "空棺", "断线的信",
                  "炉火与刀", "午夜钟响", "第二张脸", "归途", "灰烬", "最后一页"]
        chapters = []
        for i in range(n):
            no = start + i
            chapters.append({
                "no": no,
                "title": titles[(no - 1) % len(titles)],
                "goal": f"推进主线第{no}步：主角接近真相，同时暴露新的代价。",
                "conflict": "想要的东西与必须付出的代价正面冲突。",
                "turn": "一次看似有利的发现，其实是对方设好的局。",
                "hook": "结尾出现一个不该出现在这里的人。",
                "characters": ["沈砚", "顾青"],
                "threads": ["主线：青铜灯的来历"],
                "foreshadow_plant": [f"第{no}章埋下的小物件，暗示更深一层的关系"],
                "foreshadow_payoff": [],
            })
        return json.dumps({"chapters": chapters}, ensure_ascii=False)

    def _prose(self, user: str) -> str:
        outline = self._section(user, "本章大纲")
        names = self._names(user) or ["他"]
        prot, other = (names + ["她"])[0], (names + ["她"])[1]
        goal = ""
        m = re.search(r"目标[：:]\s*(.+)", outline)
        if m:
            goal = m.group(1).strip()
        beats = [
            f"{prot}推开那扇门时，屋里的灯还亮着。",
            f"{other}背对着他，手里捏着一样东西，指节发白。",
            "空气里有股铁锈味，混着旧木头受潮的甜。",
        ]
        body = [f"{prot}在巷口站了一会儿，雨丝斜着钻进领口。"]
        body.append("他想起今早那个人的眼神——不是恨，是算计。")
        body.append(beats[0])
        body.append(f"“你来得比我算的晚了半刻。”{other}没有回头。")
        body.append("“路上有人跟着。”他说。")
        body.append(beats[1])
        body.append("那东西在灯下泛着暗红，像被火燎过。")
        body.append(f"他忽然明白，{goal or '这一切'}从一开始就不是为他准备的。")
        body.append("窗外的雨停了。远处有人敲了三下钟，一下比一下慢。")
        body.append(f"{other}终于转过身来，脸上没有表情。")
        body.append("“你父亲当年，也是这么站在这里的。”")
        body.append(beats[2])
        body.append("他没有接话。掌心那道旧疤开始发烫。")
        body.append("门外传来脚步声，不止一个人。")
        body.append("灯，灭了。")
        return "\n\n".join(body)

    def _extract(self, text: str) -> str:
        names = self._names(text) or ["沈砚"]
        summary_src = re.sub(r"\s+", "", self.last_text or "")[:180]
        chars = [{
            "name": n,
            "aliases": [],
            "role": "主要人物" if i == 0 else "重要配角",
            "status": "active",
            "appearance": "",
            "personality": "",
            "background": "",
            "goal": "",
            "secret": "",
            "speech": "",
            "location": "旧宅",
            "condition": "掌心的旧疤发烫",
            "relation_note": "",
        } for i, n in enumerate(names[:4])]
        return json.dumps({
            "title": "",
            "summary": summary_src or "本章推进主线。",
            "beats": ["主角抵达旧宅", "与对方对峙", "发现旧物与父辈有关", "灯灭，门外有人"],
            "hook": "灯灭之后，门外的不止一个人。",
            "characters": chars,
            "character_updates": [{"name": c["name"], "location": c["location"],
                                   "condition": c["condition"], "goal": "", "status": "active",
                                   "note": "本章状态更新"} for c in chars],
            "relations": ([{"a": chars[0]["name"], "b": chars[1]["name"], "kind": "对峙/旧识",
                            "strength": 7, "note": "父辈旧事牵连"}]
                          if len(chars) > 1 else []),
            "world": [{"category": "item", "name": "青铜灯", "detail": "灯身有燎痕，灯灭时门外会出现脚步声。",
                       "rules": "", "importance": 4}],
            "events": [{"story_time": "雨夜", "title": "旧宅对峙", "detail": "主角在旧宅与旧识对峙，得知父辈往事。",
                        "participants": [c["name"] for c in chars[:2]], "location": "旧宅",
                        "importance": 4, "thread": "主线：青铜灯的来历"}],
            "foreshadow_planted": [{"code": "", "title": "掌心的旧疤", "detail": "旧疤在关键时刻发烫，与青铜灯有关。",
                                    "planned_payoff": 0, "importance": 3}],
            "foreshadow_touched": [],
            "foreshadow_resolved": [],
            "continuity_issues": [],
        }, ensure_ascii=False)


def build_llm(cfg: dict) -> BaseLLM:
    llm_cfg = cfg.get("llm", {})
    provider = (llm_cfg.get("provider") or "openai").lower()
    et = float(llm_cfg.get("extract_temperature", 0.25))
    if provider in {"mock", "offline", "demo"}:
        return MockLLM()
    if not llm_cfg.get("base_url"):
        raise LLMError("config.json 中缺少 llm.base_url")
    if not llm_cfg.get("api_key"):
        raise LLMError(
            "缺少 API Key。请设置环境变量 NOVEL_API_KEY，或运行 `python novel.py setup` 写入配置；"
            "也可以加 `--provider mock` 先用离线演示模式跑通流程。")
    llm = OpenAICompat(llm_cfg, extract_temperature=et)
    llm.usage_log = model_usage.log_path(cfg)
    return llm
