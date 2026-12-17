"""Explicit OpenAI-compatible endpoint routes; credentials never enter route signatures."""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit


def resolve(cfg):
    providers, task_map = cfg.get("providers", {}), cfg.get("task_providers", {})
    if not isinstance(providers, dict) or not isinstance(task_map, dict):
        raise ValueError("llm.providers 和 task_providers 必须为对象")
    resolved, public = {}, {}
    for task, alias in task_map.items():
        if not isinstance(task, str) or not task.strip() or not isinstance(alias, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", alias) or alias not in providers:
            raise ValueError("任务路由指向未定义服务商")
        raw = providers[alias]
        if not isinstance(raw, dict) or "api_key" in raw:
            raise ValueError("附加服务商必须通过 api_key_env 配置密钥")
        url, model, env = (raw.get(k, "") for k in ("base_url", "model", "api_key_env"))
        if any(not isinstance(v, str) for v in (url, model, env)) or not model.strip():
            raise ValueError("服务商地址或模型配置无效")
        parsed = urlsplit(url)
        local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or (parsed.scheme != "https" and not (local and parsed.scheme == "http")):
            raise ValueError("附加服务商须使用 HTTPS 或本地 HTTP 地址，URL 不得包含凭据")
        if env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env):
            raise ValueError("密钥环境变量名称无效")
        key = os.environ.get(env, "") if env else ""
        if (env and not key) or (not env and not local):
            raise ValueError(f"附加服务商 {alias} 缺少独立密钥环境变量")
        route = {"alias": alias, "base_url": url.rstrip("/"), "model": model, "api_key": key,
                 "timeout": raw.get("timeout", cfg.get("timeout", 300)),
                 "max_tokens": raw.get("max_tokens", cfg.get("max_tokens", 8000)),
                 "json_mode": raw.get("json_mode", cfg.get("json_mode", True)),
                 "stream_usage": raw.get("stream_usage", cfg.get("stream_usage", False))}
        if any(type(route[k]) is not int or route[k] <= 0 for k in ("timeout", "max_tokens")) or any(type(route[k]) is not bool for k in ("json_mode", "stream_usage")):
            raise ValueError("附加服务商超时、输出上限或响应选项无效")
        resolved[task] = route
        public[task] = {k: v for k, v in route.items() if k != "api_key"}
    return resolved, public
