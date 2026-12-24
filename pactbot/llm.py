"""The two AI providers and the line between them.

Claude does all league work: chat questions, screenshots, transactions, /find-missing, columns and press questions.
Grok only answers plain jokes (see banter.py). Each has its own key, model and time limit, and neither stands in for
the other: when one is down or off, its work is skipped or reported as unavailable.

  ANTHROPIC_API_KEY, ANTHROPIC_MODEL   default claude-sonnet-5-6
  XAI_API_KEY, XAI_CHAT_MODEL          default grok-4.20-0309-non-reasoning
  AI_OFF                               "grok", "claude" or both (comma-separated) to switch them off
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger("pactbot.llm")

XAI_URL = "https://api.x.ai/v1/messages"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models/"
DEFAULT_GROK_MODEL = "grok-4.20-0309-non-reasoning"
DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-6"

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
    timeout: float = 180

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    def headers(self) -> dict:
        # xAI accepts the same x-api-key / anthropic-version headers as Anthropic.
        return {"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"}


class WrongProvider(RuntimeError):
    """League work was about to go to an AI that isn't allowed to see it."""


def _get(env, name: str) -> str:
    return ((os.environ if env is None else env).get(name) or "").strip()


def _off(env, name: str) -> bool:
    return name in re.split(r"[,\s]+", _get(env, "AI_OFF").lower())


def claude_config(env=None) -> AIConfig:
    return AIConfig("anthropic", "" if _off(env, "claude") else _get(env, "ANTHROPIC_API_KEY"),
                    _get(env, "ANTHROPIC_MODEL") or DEFAULT_CLAUDE_MODEL, ANTHROPIC_URL, "Claude")


def grok_config(env=None) -> AIConfig:
    return AIConfig("xai", "" if _off(env, "grok") else _get(env, "XAI_API_KEY"),
                    _get(env, "XAI_CHAT_MODEL") or DEFAULT_GROK_MODEL, XAI_URL, "Grok", timeout=20)


def _reason(r: httpx.Response, cfg: AIConfig) -> str:
    """The provider's own words for a refusal, without the key (some providers quote part of it back)."""
    text = r.text.replace(cfg.key, "[key]") if cfg.key else r.text
    return re.sub(r"\b(xai|sk)-[\w*.\-]+", "[key]", text)[:500]


def out_of_money(r: httpx.Response | None) -> str:
    """Why the account can't pay for the call: "limit" (a spend limit set in the console), "credit", or "" for any other reply.

    These come back as a 400, the same as a bad request, so they'd otherwise be mistaken for a bad screenshot."""
    if r is None or r.status_code not in (400, 402, 403, 429):
        return ""
    said = r.text.lower()
    if "api usage limits" in said or "enforced_spend_limit_reached" in said:
        return "limit"
    return "credit" if "credit balance is too low" in said or "billing_error" in said else ""


def bad_request(r: httpx.Response) -> bool:
    """A 400 about the request itself, which sending the images another way may fix."""
    return r.status_code == 400 and not out_of_money(r)


def refused_access(e: Exception) -> bool:
    """True when the provider turned down the key or the model, which trying again won't fix."""
    return (isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 403, 404)
            and str(e.request.url) in (XAI_URL, ANTHROPIC_URL))


async def check_claude(cfg: AIConfig, http: httpx.AsyncClient | None = None) -> bool:
    """Whether the key may use the model. Asks for the model's details, so nothing is generated or billed."""
    if not cfg.enabled:
        log.warning("Claude is off: league questions, transactions, columns and press questions are unavailable")
        return False
    client = http or httpx.AsyncClient(timeout=20)
    try:
        r = await client.get(ANTHROPIC_MODELS_URL + cfg.model, headers=cfg.headers())
    except Exception as e:  # a failed check must never stop the bot from starting
        log.warning("couldn't check the Claude model %s: %s", cfg.model, type(e).__name__)
        return False
    finally:
        if http is None:
            await client.aclose()
    if r.status_code != 200:
        log.error("the Anthropic key can't use %s (%s): %s", cfg.model, r.status_code, _reason(r, cfg))
        return False
    log.info("Claude model %s is available to this key", cfg.model)
    return True


async def post_with_retry(http: httpx.AsyncClient, cfg: AIConfig, body: dict, job: str = "league work") -> httpx.Response:
    """POST one request for league work. Claude only: anything else raises before a byte is sent."""
    if cfg.provider != "anthropic" or cfg.url != ANTHROPIC_URL:
        raise WrongProvider(f"{job} can only go to Claude")
    return await send(http, cfg, body, job)


async def send(http: httpx.AsyncClient, cfg: AIConfig, body: dict, job: str) -> httpx.Response:
    """POST one Messages request. Rate limits, overloads and 5xx are retried twice; anything else is returned as is.

    Logs what kind of call it was and what it cost, never what was said."""
    r, started = None, time.monotonic()
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            r = await http.post(cfg.url, headers=cfg.headers(), json=body)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            if attempt >= len(RETRY_DELAYS):
                _log_call(cfg, body, job, started, type(e).__name__)
                raise
            log.warning("%s API %s, retrying", cfg.name, type(e).__name__)
            await asyncio.sleep(RETRY_DELAYS[attempt])
            continue
        if r.status_code not in RETRY_STATUSES or attempt >= len(RETRY_DELAYS):
            if r.status_code >= 400:
                log.warning("%s API %s for model %s: %s", cfg.name, r.status_code, body.get("model"), _reason(r, cfg))
            _log_call(cfg, body, job, started, str(r.status_code), r)
            return r
        wait = RETRY_DELAYS[attempt]
        try:
            wait = min(max(wait, float(r.headers.get("retry-after", 0))), 15.0)
        except ValueError:
            pass
        log.warning("%s API %s, retrying in %.0fs", cfg.name, r.status_code, wait)
        await asyncio.sleep(wait)
    return r


def _log_call(cfg: AIConfig, body: dict, job: str, started: float, outcome: str, r: httpx.Response | None = None) -> None:
    data = {}
    if r is not None and r.status_code == 200:
        try:
            data = r.json()
        except ValueError:
            outcome = "not JSON"
    data = data if isinstance(data, dict) else {}
    usage = data.get("usage") or {}
    tools = [b.get("name") for b in data.get("content") or [] if isinstance(b, dict) and b.get("type") == "tool_use"]
    log.info("AI call: %s, %s %s, %s, stop=%s, tools=%s, %.1fs, %s in / %s out tokens", job, cfg.name, body.get("model"), outcome,
             data.get("stop_reason"), ",".join(map(str, tools)) or "none", time.monotonic() - started,
             usage.get("input_tokens", "?"), usage.get("output_tokens", "?"))


def drop_thinking(messages: list) -> None:
    """Take every thinking block out, in place. Claude refuses them once anything sent before them has changed."""
    for m in messages:
        if m.get("role") == "assistant" and isinstance(m.get("content"), list):
            kept = [b for b in m["content"] if not (isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))]
            m["content"] = kept or [{"type": "text", "text": "(no text)"}]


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


async def complete_text(http: httpx.AsyncClient, cfg: AIConfig, system: str, user: str, max_tokens: int = 16000,
                        effort: str = "medium", job: str = "writing") -> str:
    """One Claude call without tools. Empty string when Claude is off, refuses, or the body has no text.
    max_tokens leaves room for the model's reasoning as well as the answer. effort: "low", "medium" or "high"."""
    if not cfg.enabled:
        return ""
    r = await post_with_retry(http, cfg, {
        "model": cfg.model,
        "max_tokens": max_tokens,
        "system": system,
        "output_config": {"effort": effort},
        "messages": [{"role": "user", "content": [{"type": "text", "text": user}]}],
    }, job)
    if r.status_code >= 400:
        return ""
    data = r.json()
    text = "\n".join(b["text"] for b in data.get("content") or []
                     if isinstance(b, dict) and b.get("type") == "text" and b.get("text")).strip()
    if data.get("stop_reason") == "refusal":
        log.warning("%s declined the %s request", cfg.name, job)
        return ""
    if not text or data.get("stop_reason") == "max_tokens":
        log.warning("%s reply for %s was %s (stop_reason %s)", cfg.name, job, "cut off" if text else "empty", data.get("stop_reason"))
    return text
