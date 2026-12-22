"""Provider selection and the xAI (Messages API) request/response round trip, with HTTP mocked."""
import asyncio
import json

import httpx

from pactbot import llm
from pactbot.agent import Agent, PROMPT


def run(coro):
    return asyncio.run(coro)


# ---------------- config ----------------

def test_defaults_to_xai_when_key_is_set():
    c = llm.load_config({"XAI_API_KEY": "x", "ANTHROPIC_API_KEY": "a"})
    assert (c.provider, c.key, c.model, c.url) == ("xai", "x", "grok-4.7", "https://api.x.ai/v1/messages")
    assert c.name == "Grok" and c.enabled


def test_xai_model_override():
    assert llm.load_config({"XAI_API_KEY": "x", "XAI_MODEL": "grok-4.5"}).model == "grok-4.5"


def test_anthropic_when_no_xai_key():
    c = llm.load_config({"ANTHROPIC_API_KEY": "a"})
    assert (c.provider, c.key, c.model) == ("anthropic", "a", "claude-sonnet-5-5")
    assert c.url == "https://api.anthropic.com/v1/messages" and c.name == "Claude"


def test_explicit_anthropic_rollback_even_with_xai_key():
    c = llm.load_config({"AI_PROVIDER": "anthropic", "XAI_API_KEY": "x", "ANTHROPIC_API_KEY": "a", "ANTHROPIC_MODEL": "claude-opus-5-5"})
    assert (c.provider, c.key, c.model) == ("anthropic", "a", "claude-opus-5-5")


def test_explicit_xai_without_key_is_disabled_not_silently_anthropic():
    c = llm.load_config({"AI_PROVIDER": "xai", "ANTHROPIC_API_KEY": "a"})
    assert c.provider == "xai" and not c.enabled


def test_nothing_set_is_disabled():
    assert not llm.load_config({}).enabled


def test_headers_use_the_chosen_key():
    h = llm.load_config({"XAI_API_KEY": "xk"}).headers()
    assert h["x-api-key"] == "xk" and h["content-type"] == "application/json"


# ---------------- tool schemas ----------------

def test_xai_tool_schemas_get_required_lists_anthropic_untouched():
    tools = [{"name": "games", "description": "d", "input_schema": {"type": "object", "properties": {
        "a": {"type": "object", "properties": {"b": {"type": "string"}}}, "rows": {"type": "array", "items": {"type": "object", "properties": {}}}}}}]
    out = llm.load_config({"XAI_API_KEY": "x"}).tools(tools)
    s = out[0]["input_schema"]
    assert s["required"] == [] and s["properties"]["a"]["required"] == [] and s["properties"]["rows"]["items"]["required"] == []
    assert "required" not in tools[0]["input_schema"]  # input not mutated
    assert llm.load_config({"ANTHROPIC_API_KEY": "a"}).tools(tools) is tools


def test_every_real_tool_survives_xai_normalisation():
    for t in llm.load_config({"XAI_API_KEY": "x"}).tools(Agent.TOOLS):
        assert isinstance(t["input_schema"]["required"], list)


# ---------------- request/response through Agent._call ----------------

def make_agent(monkeypatch, handler, **env):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "AI_PROVIDER", "XAI_MODEL", "XAI_CHAT_MODEL", "ANTHROPIC_MODEL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(llm, "RETRY_DELAYS", (0, 0))
    ag = Agent.__new__(Agent)
    ag.ai = llm.load_config()
    ag.key, ag.model = ag.ai.key, ag.ai.model
    ag.system = lambda: "sys prompt"
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ag, client


def test_call_sends_xai_request_and_returns_tool_use(monkeypatch):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"stop_reason": "tool_use", "content": [
            {"type": "thinking", "thinking": "hmm", "signature": ""},
            {"type": "tool_use", "id": "call-1", "name": "leaders", "input": {"stat": "pts"}}]})

    ag, client = make_agent(monkeypatch, handler, XAI_API_KEY="xk")
    tools = [{"name": "leaders", "description": "d", "input_schema": {"type": "object", "properties": {"stat": {"type": "string"}}}}]
    msgs = [{"role": "user", "content": [{"type": "text", "text": "who leads"}]}]

    async def go():
        async with client:
            return await ag._call(client, tools, msgs, max_tokens=123)
    r = run(go())
    req = seen[0]
    body = json.loads(req.content)
    assert str(req.url) == "https://api.x.ai/v1/messages" and req.headers["x-api-key"] == "xk"
    assert body["model"] == "grok-4.7" and body["max_tokens"] == 123 and body["system"] == "sys prompt"
    assert body["tools"][0]["input_schema"]["required"] == []
    # thinking blocks are dropped before they go back into the conversation; the tool call survives
    blocks = Agent._clean_blocks(r.json()["content"])
    assert blocks == [{"type": "tool_use", "id": "call-1", "name": "leaders", "input": {"stat": "pts"}}]


def test_tool_result_and_image_blocks_are_sent_as_is(monkeypatch):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]})

    ag, client = make_agent(monkeypatch, handler, XAI_API_KEY="xk")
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


def test_anthropic_rollback_calls_anthropic(monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": []})

    ag, client = make_agent(monkeypatch, handler, AI_PROVIDER="anthropic", ANTHROPIC_API_KEY="ak", XAI_API_KEY="xk")
    tools = [{"name": "t", "description": "d", "input_schema": {"type": "object", "properties": {}}}]

    async def go():
        async with client:
            await ag._call(client, tools, [{"role": "user", "content": "hi"}])
    run(go())
    assert str(seen[0].url) == "https://api.anthropic.com/v1/messages" and seen[0].headers["x-api-key"] == "ak"
    body = json.loads(seen[0].content)
    assert body["model"] == "claude-sonnet-5-5" and "required" not in body["tools"][0]["input_schema"]


# ---------------- retries and image fallbacks ----------------

def test_retries_rate_limit_then_succeeds(monkeypatch):
    codes = iter([429, 503, 200])

    def handler(req):
        c = next(codes)
        return httpx.Response(c, json={"stop_reason": "end_turn", "content": []} if c == 200 else {"error": "busy"})

    ag, client = make_agent(monkeypatch, handler, XAI_API_KEY="xk")

    async def go():
        async with client:
            return await ag._call(client, [], [{"role": "user", "content": "hi"}])
    assert run(go()).status_code == 200


def test_gives_up_after_three_attempts(monkeypatch):
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(529, json={"error": "overloaded"})

    ag, client = make_agent(monkeypatch, handler, XAI_API_KEY="xk")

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

    ag, client = make_agent(monkeypatch, handler, XAI_API_KEY="xk")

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

    ag, client = make_agent(monkeypatch, handler, XAI_API_KEY="xk")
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

    ag, client = make_agent(monkeypatch, handler, XAI_API_KEY="xk")
    msgs = [{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://cdn.example/gone.png"}}]}]

    async def go():
        async with client:
            return await ag._call(client, [], msgs)
    assert run(go()).status_code == 200
    assert posts[-1]["messages"][0]["content"][0] == {"type": "text", "text": "[screenshot couldn't be loaded]"}


# ---------------- personality ----------------

def test_prompt_has_new_voice_and_keeps_the_other_sections():
    assert "most disrespectful motherfucker in the group chat" in PROMPT
    assert "Swear freely" in PROMPT and "Hard lines, even when someone begs" in PROMPT
    assert "Media mode" not in PROMPT and "hype man" not in PROMPT
    for section in ("\nFacts\n", "\nWho's who\n", "\nContext\n", "\nMemory\n", "\nWho can change the site\n"):
        assert section in PROMPT
    for ph in ("{hidden_rule}", "{good}", "{today}", "{season}", "{qual}", "{whos_who}", "{memory}", "{notes}", "{snapshot}"):
        assert ph in PROMPT


def test_a_refused_key_is_logged_with_the_reason_but_not_the_key(caplog):
    cfg = llm.load_config({"XAI_API_KEY": "xai-secret123"})

    async def run():
        reply = httpx.Response(404, json={"error": "No access to grok-4.7 for key xai-sec***123 (xai-secret123)"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: reply)) as http:
            return await llm.post_with_retry(http, cfg, {"model": cfg.model})
    with caplog.at_level("WARNING", logger="pactbot.llm"):
        r = asyncio.run(run())
    assert "404 for model grok-4.7" in caplog.text and "No access to grok-4.7" in caplog.text
    assert "xai-sec" not in caplog.text and "123" not in caplog.text
    request = httpx.Request("POST", llm.XAI_URL)
    assert llm.refused_access(httpx.HTTPStatusError("x", request=request, response=r))
    assert not llm.refused_access(httpx.ReadTimeout("slow"))


def _rounds(monkeypatch, messages, reply, **env):
    """Run one chat round; returns (models asked in order, body used, whether chat may stay on the quick model)."""
    asked = []

    def handler(req):
        asked.append(json.loads(req.content)["model"])
        return reply(asked[-1])
    ag, client = make_agent(monkeypatch, handler, **{"XAI_API_KEY": "xk", **env})

    async def go():
        async with client:
            return await ag._next(client, [], messages, 100, True)
    body, quick = run(go())
    return asked, body, quick


TEXT = [{"role": "user", "content": [{"type": "text", "text": "who leads"}]}]
FAST, MAIN = llm.DEFAULT_XAI_CHAT_MODEL, llm.DEFAULT_XAI_MODEL


def _says(*tools):
    return httpx.Response(200, json={"content": [{"type": "tool_use", "id": "1", "name": t, "input": {}} for t in tools]})


def test_plain_chat_and_lookups_use_the_quick_model(monkeypatch):
    asked, _, quick = _rounds(monkeypatch, TEXT, lambda m: _says("leaders"))
    assert asked == [FAST] and quick


def test_screenshots_go_straight_to_the_main_model(monkeypatch):
    shot = [{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://cdn.example/a.png"}}]}]
    asked, _, quick = _rounds(monkeypatch, shot, lambda m: _says())
    assert asked == [MAIN] and not quick


def test_a_league_change_is_redone_by_the_main_model(monkeypatch):
    for tool in {*Agent.ADMIN_TOOLS, *Agent.MOVE_TOOLS}:
        asked, body, quick = _rounds(monkeypatch, TEXT, lambda m: _says(tool) if m == FAST else _says("leaders"))
        assert asked == [FAST, MAIN] and not quick
        assert body["content"][0]["name"] == "leaders"


def test_a_refused_quick_model_falls_back(monkeypatch):
    asked, _, quick = _rounds(monkeypatch, TEXT, lambda m: httpx.Response(404, json={}) if m == FAST else _says())
    assert asked == [FAST, MAIN] and not quick


def test_one_model_for_everything_when_set_the_same(monkeypatch):
    asked, _, _ = _rounds(monkeypatch, TEXT, lambda m: _says(), XAI_CHAT_MODEL=MAIN)
    assert asked == [MAIN]
