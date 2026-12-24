"""The two provider settings and the Claude request/response round trip, with HTTP mocked."""
import asyncio
import json

import httpx
import pytest

from pactbot import llm
from pactbot.agent import Agent, PROMPT


def run(coro):
    return asyncio.run(coro)


# ---------------- config ----------------

BOTH = {"XAI_API_KEY": "x", "ANTHROPIC_API_KEY": "a"}


def test_each_ai_has_its_own_key_model_and_address():
    c, g = llm.claude_config(BOTH), llm.grok_config(BOTH)
    assert (c.provider, c.key, c.model, c.url, c.name) == ("anthropic", "a", "claude-sonnet-5-6", "https://api.anthropic.com/v1/messages", "Claude")
    assert (g.provider, g.key, g.model, g.url, g.name) == ("xai", "x", "grok-4.20-0309-non-reasoning", "https://api.x.ai/v1/messages", "Grok")
    assert g.timeout < c.timeout


def test_models_can_be_changed_separately():
    env = {**BOTH, "ANTHROPIC_MODEL": "claude-opus-5-6", "XAI_CHAT_MODEL": "grok-x"}
    assert llm.claude_config(env).model == "claude-opus-5-6" and llm.grok_config(env).model == "grok-x"


def test_a_missing_key_never_borrows_the_other_ai():
    assert not llm.claude_config({"XAI_API_KEY": "x"}).enabled and not llm.grok_config({"ANTHROPIC_API_KEY": "a"}).enabled
    assert llm.claude_config({**BOTH, "AI_PROVIDER": "xai"}).provider == "anthropic"  # the old switch does nothing


@pytest.mark.parametrize("off, claude, grok", [("", True, True), ("grok", True, False), ("Claude", False, True), ("grok, claude", False, False)])
def test_the_off_switch(off, claude, grok):
    env = {**BOTH, "AI_OFF": off}
    assert (llm.claude_config(env).enabled, llm.grok_config(env).enabled) == (claude, grok)


def test_league_work_cannot_be_sent_to_grok():
    hit = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: hit.append(r) or httpx.Response(200, json={}))) as http:
            await llm.post_with_retry(http, llm.grok_config(BOTH), {"model": "m"})
    with pytest.raises(llm.WrongProvider):
        run(go())
    assert not hit


@pytest.mark.parametrize("status, ok", [(200, True), (401, False), (404, False)])
def test_the_startup_check_generates_nothing(status, ok, caplog):
    seen = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(status, json={"error": "no a-key"}))) as http:
            return await llm.check_claude(llm.claude_config({"ANTHROPIC_API_KEY": "sk-ant-secret"}), http)
    with caplog.at_level("INFO", logger="pactbot.llm"):
        assert run(go()) is ok
    assert [(r.method, str(r.url)) for r in seen] == [("GET", "https://api.anthropic.com/v1/models/claude-sonnet-5-6")]
    assert "secret" not in caplog.text


# ---------------- request/response through Agent._call ----------------

def make_agent(monkeypatch, handler, **env):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "AI_OFF", "XAI_CHAT_MODEL", "ANTHROPIC_MODEL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(llm, "RETRY_DELAYS", (0, 0))
    ag = Agent.__new__(Agent)
    ag.ai = llm.claude_config()
    ag.system = lambda: "sys prompt"
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ag, client


def test_call_sends_a_claude_request_and_returns_tool_use(monkeypatch):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"stop_reason": "tool_use", "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "tool_use", "id": "call-1", "name": "leaders", "input": {"stat": "pts"}}]})

    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")
    tools = [{"name": "leaders", "description": "d", "input_schema": {"type": "object", "properties": {"stat": {"type": "string"}}}}]
    msgs = [{"role": "user", "content": [{"type": "text", "text": "who leads"}]}]

    async def go():
        async with client:
            return await ag._call(client, tools, msgs, max_tokens=123)
    r = run(go())
    req = seen[0]
    body = json.loads(req.content)
    assert str(req.url) == "https://api.anthropic.com/v1/messages" and req.headers["x-api-key"] == "ak"
    assert body["model"] == "claude-sonnet-5-6" and body["max_tokens"] == 123 and body["system"] == "sys prompt"
    assert body["tools"] == tools
    # Claude's reasoning goes back exactly as it came, along with the tool call
    blocks = Agent._clean_blocks(r.json()["content"])
    assert blocks == [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "tool_use", "id": "call-1", "name": "leaders", "input": {"stat": "pts"}}]


def test_tool_result_and_image_blocks_are_sent_as_is(monkeypatch):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]})

    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")
    img = {"type": "image", "source": {"type": "url", "url": "https://cdn.example/a.png"}}
    msgs = [{"role": "user", "content": [{"type": "text", "text": "q"}, img]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "view_images", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "m"}, img]}]}]

    async def go():
        async with client:
            await ag._call(client, [], msgs)
    run(go())
    sent = seen[0]["messages"]
    assert sent[0]["content"][1] == img and sent[2]["content"][0]["content"][1] == img


# ---------------- retries and image fallbacks ----------------

def test_retries_rate_limit_then_succeeds(monkeypatch):
    codes = iter([429, 503, 200])

    def handler(req):
        c = next(codes)
        return httpx.Response(c, json={"stop_reason": "end_turn", "content": []} if c == 200 else {"error": "busy"})

    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")

    async def go():
        async with client:
            return await ag._call(client, [], [{"role": "user", "content": "hi"}])
    assert run(go()).status_code == 200


def test_gives_up_after_three_attempts(monkeypatch):
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(529, json={"error": "overloaded"})

    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")

    async def go():
        async with client:
            await ag._call(client, [], [{"role": "user", "content": "hi"}])
    try:
        run(go())
        assert False, "should raise"
    except httpx.HTTPStatusError:
        pass
    assert len(n) == 3


def test_bad_request_does_not_retry_without_images(monkeypatch):
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(400, json={"error": "bad"})

    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")

    async def go():
        async with client:
            await ag._call(client, [], [{"role": "user", "content": "hi"}])
    try:
        run(go())
    except httpx.HTTPStatusError:
        pass
    assert len(n) == 1


def test_400_on_image_url_inlines_the_image_then_succeeds(monkeypatch):
    posts = []

    def handler(req: httpx.Request):
        if req.method == "GET":
            return httpx.Response(200, content=b"\x89PNGfake", headers={"content-type": "image/png"})
        body = json.loads(req.content)
        posts.append(body)
        src = body["messages"][0]["content"][1]["source"]
        if src["type"] == "url":
            return httpx.Response(400, json={"error": "image_download_error"})
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": "read it"}]})

    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")
    msgs = [{"role": "user", "content": [{"type": "text", "text": "q"}, {"type": "image", "source": {"type": "url", "url": "https://cdn.example/a.png"}}]}]

    async def go():
        async with client:
            return await ag._call(client, [], msgs)
    assert run(go()).status_code == 200
    assert len(posts) == 2
    src = posts[1]["messages"][0]["content"][1]["source"]
    assert src["type"] == "base64" and src["media_type"] == "image/png" and src["data"]


def test_400_with_undownloadable_image_swaps_in_a_note(monkeypatch):
    posts = []

    def handler(req: httpx.Request):
        if req.method == "GET":
            return httpx.Response(404)
        body = json.loads(req.content)
        posts.append(body)
        has_image = any(b.get("type") == "image" for m in body["messages"] for b in m["content"] if isinstance(b, dict))
        return httpx.Response(400 if has_image else 200, json={"stop_reason": "end_turn", "content": []})

    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")
    msgs = [{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://cdn.example/gone.png"}}]}]

    async def go():
        async with client:
            return await ag._call(client, [], msgs)
    assert run(go()).status_code == 200
    assert posts[-1]["messages"][0]["content"][0] == {"type": "text", "text": "[screenshot couldn't be loaded]"}


def test_changing_an_image_takes_out_earlier_reasoning(monkeypatch):
    posts = []

    def handler(req):
        if req.method == "GET":
            return httpx.Response(404)
        posts.append(json.loads(req.content))
        return httpx.Response(400 if len(posts) == 1 else 200, json={"stop_reason": "end_turn", "content": []})
    ag, client = make_agent(monkeypatch, handler, ANTHROPIC_API_KEY="ak")
    msgs = [{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://cdn.example/gone.png"}}]},
            {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "tool_use", "id": "t", "name": "games", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]}]

    async def go():
        async with client:
            await ag._call(client, [], msgs)
    run(go())
    assert "thinking" in json.dumps(posts[0]) and "thinking" not in json.dumps(posts[1])


# ---------------- personality ----------------

def test_prompt_has_new_voice_and_keeps_the_other_sections():
    assert "most disrespectful motherfucker in the group chat" in PROMPT
    assert "Swear freely" in PROMPT and "No slurs." in PROMPT and "nigga" not in PROMPT.lower()
    assert "Media mode" not in PROMPT and "hype man" not in PROMPT
    for section in ("\nFacts\n", "\nWho's who\n", "\nContext\n", "\nMemory\n", "\nWho can change the site\n"):
        assert section in PROMPT
    for ph in ("{hidden_rule}", "{good}", "{today}", "{season}", "{qual}", "{whos_who}", "{memory}", "{notes}", "{snapshot}"):
        assert ph in PROMPT


def test_a_refused_key_is_logged_with_the_reason_but_not_the_key(caplog):
    cfg = llm.grok_config({"XAI_API_KEY": "xai-secret123", "XAI_CHAT_MODEL": "grok-4.7"})

    async def run():
        reply = httpx.Response(404, json={"error": "No access to grok-4.7 for key xai-sec***123 (xai-secret123)"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: reply)) as http:
            return await llm.send(http, cfg, {"model": cfg.model}, "joke")
    with caplog.at_level("WARNING", logger="pactbot.llm"):
        r = asyncio.run(run())
    assert "404 for model grok-4.7" in caplog.text and "No access to grok-4.7" in caplog.text
    assert "xai-sec" not in caplog.text and "123" not in caplog.text
    request = httpx.Request("POST", llm.XAI_URL)
    assert llm.refused_access(httpx.HTTPStatusError("x", request=request, response=r))
    assert not llm.refused_access(httpx.ReadTimeout("slow"))
