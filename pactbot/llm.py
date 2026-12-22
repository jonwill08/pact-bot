"""Which AI provider PactBot talks to, and the few places the two providers differ.

Both providers are called through the same Anthropic-style Messages API, so the agent loop, the tool schemas and the
image blocks are shared. xAI serves that API at https://api.x.ai/v1/messages (tool use and image blocks included).

  AI_PROVIDER=xai | anthropic     default: xai when XAI_API_KEY is set, otherwise anthropic
  XAI_API_KEY, XAI_MODEL          default model grok-4.7
  XAI_CHAT_MODEL                  quicker model for plain @mention chat, default grok-4.20-0309-non-reasoning.
                                  Set it to the same value as XAI_MODEL to use one model for everything.
  ANTHROPIC_API_KEY, ANTHROPIC_MODEL   default claude-sonnet-5-5 (the rollback path)
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
from dataclasses import dataclass

import httpx

log = logging.getLogger("pactbot.llm")

XAI_URL = "https://api.x.ai/v1/messages"
XAI_RESPONSES_URL = "https://api.x.ai/v1/responses"  # the xAI endpoint that takes a reasoning effort
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_XAI_MODEL = "grok-4.7"
DEFAULT_XAI_CHAT_MODEL = "grok-4.20-0309-non-reasoning"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"

RETRY_STATUSES = {429, 500, 502, 503, 504, 529}
RETRY_DELAYS = (2.0, 6.0)  # seconds before the 2nd and 3rd attempt
MAX_INLINE_BYTES = 15 * 1024 * 1024


@dataclass(frozen=True)
class AIConfig:
    provider: str  # "xai" or "anthropic"
    key: str
    model: str
    url: str
    name: str      # what to call it in user-facing errors
    chat_model: str = ""  # quicker model for plain chat; empty means use model

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    def headers(self) -> dict:
        # xAI accepts the same x-api-key / anthropic-version headers as Anthropic.
        return {"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    def tools(self, tools: list) -> list:
        """xAI rejects an object schema with no "required" list (Anthropic doesn't care). Add empty ones."""
        if self.provider != "xai":
            return tools
        return [{**t, "input_schema": _with_required(t.get("input_schema") or {"type": "object", "properties": {}})} for t in tools]


def _with_required(schema):
    if isinstance(schema, list):
        return [_with_required(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _with_required(v) for k, v in schema.items()}
    if out.get("type") == "object" and not isinstance(out.get("required"), list):
        out["required"] = []
    return out


def load_config(env=None) -> AIConfig:
    env = os.environ if env is None else env
    xai_key = (env.get("XAI_API_KEY") or "").strip()
    want = (env.get("AI_PROVIDER") or "").strip().lower()
    if want not in ("xai", "grok", "anthropic", "claude"):
        want = "xai" if xai_key else "anthropic"
    if want in ("xai", "grok"):
        return AIConfig("xai", xai_key, (env.get("XAI_MODEL") or "").strip() or DEFAULT_XAI_MODEL, XAI_URL, "Grok",
                        (env.get("XAI_CHAT_MODEL") or "").strip() or DEFAULT_XAI_CHAT_MODEL)
    return AIConfig("anthropic", (env.get("ANTHROPIC_API_KEY") or "").strip(),
                    (env.get("ANTHROPIC_MODEL") or "").strip() or DEFAULT_ANTHROPIC_MODEL, ANTHROPIC_URL, "Claude")


def _reason(r: httpx.Response, cfg: AIConfig) -> str:
    """The provider's own words for a refusal, without the key (some providers quote part of it back)."""
    text = r.text.replace(cfg.key, "[key]") if cfg.key else r.text
    return re.sub(r"\b(xai|sk)-[\w*.\-]+", "[key]", text)[:500]


def refused_access(e: Exception) -> bool:
    """True when the provider turned down the key or the model, which trying again won't fix."""
    return (isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403, 404)
            and str(e.request.url) in (XAI_URL, ANTHROPIC_URL))


async def post_with_retry(http: httpx.AsyncClient, cfg: AIConfig, body: dict) -> httpx.Response:
    """POST one Messages request. Rate limits, overloads and 5xx are retried twice; anything else is returned as is."""
    r = None
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            r = await http.post(cfg.url, headers=cfg.headers(), json=body)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            if attempt >= len(RETRY_DELAYS):
                raise
            log.warning("%s API %s, retrying", cfg.name, type(e).__name__)
            await asyncio.sleep(RETRY_DELAYS[attempt])
            continue
        if r.status_code not in RETRY_STATUSES or attempt >= len(RETRY_DELAYS):
            if r.status_code >= 400:
                log.warning("%s API %s for model %s: %s", cfg.name, r.status_code, body.get("model"), _reason(r, cfg))
            return r
        wait = RETRY_DELAYS[attempt]
        try:
            wait = min(max(wait, float(r.headers.get("retry-after", 0))), 15.0)
        except ValueError:
            pass
        log.warning("%s API %s, retrying in %.0fs", cfg.name, r.status_code, wait)
        await asyncio.sleep(wait)
    return r


def has_images(messages: list) -> bool:
    return next(_image_blocks(messages), None) is not None


def _image_blocks(messages: list):
    """Every image block in the conversation, including those inside tool results."""
    for m in messages:
        if not isinstance(m.get("content"), list):
            continue
        for b in m["content"]:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "image":
                yield b
            elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                for x in b["content"]:
                    if isinstance(x, dict) and x.get("type") == "image":
                        yield x


async def inline_images(http: httpx.AsyncClient, messages: list) -> bool:
    """Download URL images ourselves and send them as base64, in place. For when the provider couldn't fetch a link."""
    changed = False
    for b in _image_blocks(messages):
        src = b.get("source") or {}
        if src.get("type") != "url":
            continue
        try:
            r = await http.get(src["url"], timeout=20, follow_redirects=True)
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if r.status_code != 200 or not ctype.startswith("image/") or len(r.content) > MAX_INLINE_BYTES:
                continue
            b["source"] = {"type": "base64", "media_type": ctype, "data": base64.b64encode(r.content).decode()}
            changed = True
        except Exception:
            log.warning("couldn't download image for inlining", exc_info=True)
    return changed


def swap_images_for_note(messages: list) -> bool:
    """Replace every image with a text note, in place. Last resort so one bad link doesn't fail the whole question."""
    hit = False

    def swap(blocks: list) -> bool:
        found = False
        for i, b in enumerate(blocks):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "image":
                blocks[i] = {"type": "text", "text": "[screenshot couldn't be loaded]"}
                found = True
            elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                found = swap(b["content"]) or found
        return found

    for m in messages:
        if isinstance(m.get("content"), list):
            hit = swap(m["content"]) or hit
    return hit


async def _complete_with_effort(http: httpx.AsyncClient, cfg: AIConfig, system: str, user: str, max_tokens: int, effort: str) -> str | None:
    """One xAI Responses call at a set reasoning effort. None when xAI turned the request down."""
    r = await http.post(XAI_RESPONSES_URL, headers={"authorization": f"Bearer {cfg.key}"}, json={
        "model": cfg.model, "instructions": system, "input": user, "reasoning": {"effort": effort},
        "max_output_tokens": max_tokens, "store": False})
    if r.status_code >= 400:
        log.warning("%s API %s at %s effort for model %s: %s", cfg.name, r.status_code, effort, cfg.model, _reason(r, cfg))
        return None
    parts = [c.get("text") or "" for item in r.json().get("output") or [] if item.get("type") == "message"
             for c in item.get("content") or [] if c.get("type") == "output_text"]
    return "\n".join(p for p in parts if p).strip()


async def complete_text(http: httpx.AsyncClient, cfg: AIConfig, system: str, user: str, max_tokens: int = 8000,
                        effort: str | None = None) -> str:
    """One non-tool Messages call. Empty string when the provider is off or the body has no text.
    max_tokens leaves room for the model's reasoning as well as the answer.
    effort ("low", "medium", "high"): how long Grok's main model thinks first. Left out, it uses its slowest default."""
    if not cfg.enabled:
        return ""
    if effort and cfg.provider == "xai" and cfg.model != cfg.chat_model:
        text = await _complete_with_effort(http, cfg, system, user, max_tokens, effort)
        if text:
            return text
    body = {
        "model": cfg.model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": [{"type": "text", "text": user}]}],
    }
    r = await post_with_retry(http, cfg, body)
    if r.status_code >= 400:
        log.warning("%s editorial complete failed: %s", cfg.name, r.status_code)
        return ""
    data = r.json()
    parts = []
    for block in data.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            parts.append(block["text"])
    text = "\n".join(parts).strip()
    if not text or data.get("stop_reason") == "max_tokens":
        log.warning("%s editorial reply was %s (stop_reason %s)", cfg.name, "cut off" if text else "empty", data.get("stop_reason"))
    return text
