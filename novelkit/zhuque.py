"""腾讯云 EdgeOne Makers 朱雀文本检测，按次请求，无重试或重定向。

接口文档 https://cloud.tencent.com/document/product/1552/137539
"""
from __future__ import annotations

import http.client
import json
import os
from contextlib import closing


class ZhuqueError(RuntimeError):
    """可直接显示给用户的错误，避免回显请求、响应及鉴权信息。"""


def _check_key(key: str) -> str:
    if not isinstance(key, str) or not key.strip():
        raise ZhuqueError("请先设置环境变量 MAKERS_MODELS_KEY。")
    key = key.strip()
    if not all("!" <= char <= "~" for char in key):
        raise ZhuqueError("请检查 MAKERS_MODELS_KEY 是否包含空格或非法字符。")
    return key


def require_key() -> str:
    return _check_key(os.getenv("MAKERS_MODELS_KEY", ""))


def _fraction(value: object) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ZhuqueError("朱雀返回的比例或置信度无效。")
    return float(value)


def _parse(data: dict) -> dict:
    if not isinstance(data, dict) or data.get("status") != "success":
        raise ZhuqueError("朱雀未返回成功结果，请检查模型权限、额度和文本长度。")
    ratios = data.get("labels_ratio")
    if not isinstance(ratios, dict):
        raise ZhuqueError("朱雀未返回分类占比。")
    human, ai, suspected = (_fraction(ratios.get(k)) for k in ("0", "1", "2"))
    # 允许服务端分别对三项占比四舍五入。
    if abs(human + ai + suspected - 1) > 0.015:
        raise ZhuqueError("朱雀返回的分类占比合计异常。")

    items = data.get("segment_labels")
    if not isinstance(items, list) or not items:
        raise ZhuqueError("朱雀未返回有效分段。")
    segments = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise ZhuqueError("朱雀返回的分段格式无效。")
        label = item.get("label")
        if type(label) is not int or label not in (0, 1, 2):
            raise ZhuqueError("朱雀返回的分段标签无效。")
        segment = {"text": item["text"], "label": label, "conf": _fraction(item.get("conf"))}
        if type(item.get("order")) is int:
            segment["order"] = item["order"]
        pos = item.get("position")
        # 线上多段响应使用 [起点, 长度]，后面的段长可以小于起点。保留接口原值。
        if isinstance(pos, list) and len(pos) == 2 and all(type(n) is int and n >= 0 for n in pos):
            segment["position"] = pos
        segments.append(segment)

    # usage 是模型内部统计，不能用来补缺失的 Makers 实际用量。
    usage = data.get("makers_models_usage")
    tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    if type(tokens) is not int or tokens < 0:
        tokens = None
    return {"human": human, "ai": ai, "suspected": suspected, "segments": segments, "tokens": tokens}


def classify(text: str, key: str) -> dict:
    """将一份正文原样提交给官方接口，结果中的三项占比均为 0–1。"""
    key = _check_key(key)
    if not isinstance(text, str) or not text.strip():
        raise ZhuqueError("待检测正文为空。")
    payload = json.dumps({"text": text, "is_merge": False}, ensure_ascii=False)
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    # 显式连接固定主机。http.client 不跟随重定向，避免向其他地址转发密钥或正文。
    try:
        with closing(http.client.HTTPSConnection("ai-gateway.edgeone.link", timeout=60)) as conn:
            conn.request("POST", "/v1/providers/zhuque-text/classify", payload.encode("utf-8"), headers)
            response = conn.getresponse()
            if response.status != 200:
                hint = {401: "请检查密钥。", 403: "请检查模型权限。", 413: "请缩短文本。",
                        429: "请检查额度或稍后再试。"}.get(response.status, "")
                raise ZhuqueError(f"朱雀请求失败（HTTP {response.status}）。{hint}")
            body = response.read()
    except (OSError, http.client.HTTPException, UnicodeError):
        raise ZhuqueError("朱雀连接失败或响应中断，请检查网络。") from None
    try:
        return _parse(json.loads(body.decode("utf-8")))
    except (ValueError, RecursionError):
        raise ZhuqueError("朱雀返回的数据不是有效的 JSON。") from None
