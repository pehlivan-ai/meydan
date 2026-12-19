import time

import httpx
import pytest

from meydan.llm import LLM, LLMSettings, parse_spec, retrying_transport


def settings(**kw) -> LLMSettings:
    return LLMSettings(model="openrouter:x/y", openrouter_api_key="k", **kw)


def test_parse_spec():
    assert parse_spec("openrouter:deepseek/deepseek-v4.1-flash") == (
        "openrouter",
        "deepseek/deepseek-v4.1-flash",
        None,
    )
    assert parse_spec("vertex:gemini-3-flash-preview@global") == (
        "vertex",
        "gemini-3-flash-preview",
        "global",
    )
    with pytest.raises(ValueError):
        parse_spec("no-provider")


def client(handler, **kw) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=retrying_transport(settings(**kw), httpx.MockTransport(handler))
    )


async def test_retries_429_then_503_then_succeeds_honouring_retry_after():
    calls: list[float] = []

    def handler(request):
        calls.append(time.monotonic())
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if len(calls) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    async with client(handler) as c:
        r = await c.get("https://example.test/")
    assert r.status_code == 200
    assert len(calls) == 3
    assert calls[1] - calls[0] >= 0.9  # waited for Retry-After


async def test_does_not_retry_client_errors():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(400)

    async with client(handler) as c:
        r = await c.get("https://example.test/")
    assert r.status_code == 400
    assert len(calls) == 1


async def test_gives_up_after_max_attempts():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500)

    async with client(handler, max_attempts=3) as c:
        with pytest.raises(httpx.HTTPStatusError):
            await c.get("https://example.test/")
    assert len(calls) == 3


def test_builds_fallback_chain():
    llm = LLM(settings(fallback_models=["openrouter:a/b"]))
    assert type(llm.get_model()).__name__ == "FallbackModel"
    assert type(llm.get_model(fallbacks=[])).__name__ == "ConcurrencyLimitedModel"


def test_missing_key_is_a_clear_error():
    llm = LLM(LLMSettings(model="openrouter:x/y", openrouter_api_key=""))
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        llm.get_model()


def test_vertex_openai_spec_names_a_publisher_model_and_a_location():
    assert parse_spec("vertex-openai:deepseek-ai/deepseek-v4.1-flash-maas@global") == (
        "vertex-openai",
        "deepseek-ai/deepseek-v4.1-flash-maas",
        "global",
    )


def test_vertex_openai_url_is_global_or_regional():
    from meydan.llm import vertex_openai_url

    assert vertex_openai_url("p", "global") == (
        "https://aiplatform.googleapis.com/v1/projects/p/locations/global/endpoints/openapi"
    )
    assert vertex_openai_url("p", "europe-west4") == (
        "https://europe-west4-aiplatform.googleapis.com/v1/projects/p/locations/europe-west4"
        "/endpoints/openapi"
    )


def test_vertex_openai_refuses_a_name_without_its_publisher_and_needs_a_project():
    import pytest

    llm = LLM(LLMSettings(model="x:y", gcp_project="p"))
    with pytest.raises(ValueError, match="publisher"):
        llm.model("vertex-openai:deepseek-v4.1-flash-maas")
    with pytest.raises(RuntimeError, match="GCP_PROJECT"):
        LLM(LLMSettings(model="x:y")).model("vertex-openai:deepseek-ai/x")


async def test_google_auth_puts_a_fresh_bearer_on_each_request():
    import httpx

    from meydan.llm import GoogleAuth

    class Creds:
        def __init__(self):
            self.valid, self.token, self.refreshed = False, None, 0

        def refresh(self, request):
            self.refreshed += 1
            self.valid, self.token = True, f"t{self.refreshed}"

    auth = GoogleAuth.__new__(GoogleAuth)
    auth.credentials = Creds()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), auth=auth) as c:
        await c.get("https://x/a")
        await c.get("https://x/b")  # still valid: no second refresh
        auth.credentials.valid = False  # expired
        await c.get("https://x/c")
    assert seen == ["Bearer t1", "Bearer t1", "Bearer t2"]


# --- thinking: one setting, each provider's own words ---

OPENROUTER = "openrouter:deepseek/deepseek-v4.1-flash-1017"
VERTEX_OPENAI = "vertex-openai:deepseek-ai/deepseek-v4.1-flash-1017-maas@global"


async def asked_for(thinking, *specs, agent=None, refuse_first=False) -> list[dict]:
    """What the providers were asked, request by request, with the real models in between."""
    import json

    from pydantic_ai import Agent

    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append({k: body[k] for k in ("reasoning", "reasoning_effort") if k in body})
        if refuse_first and len(asked) == 1:
            return httpx.Response(400, json={"error": {"message": "no", "code": 400}})
        return httpx.Response(
            200,
            json={
                "id": "1",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "provider": "p",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "native_finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    llm = LLM(
        LLMSettings(
            model=specs[0],
            fallback_models=list(specs[1:]),
            openrouter_api_key="k",
            gcp_project="p",
            thinking=thinking,
        )
    )
    # Both are cached properties: what is set here is what the models are built with.
    llm.http_client = llm.google_http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(answer)
    )
    await Agent(llm.get_model(), model_settings=agent).run("hi")
    return asked


@pytest.mark.parametrize("level", ["low", "medium", "high", "max"])
async def test_the_same_level_reaches_both_providers(level):
    [openrouter] = await asked_for(level, OPENROUTER)
    [vertex] = await asked_for(level, VERTEX_OPENAI)
    assert openrouter["reasoning"]["effort"] == vertex["reasoning_effort"] == level


async def test_off_is_said_and_not_set_says_nothing():
    assert await asked_for(False, OPENROUTER) == [{"reasoning": {"effort": "none"}}]
    assert await asked_for(False, VERTEX_OPENAI) == [{"reasoning_effort": "none"}]
    assert await asked_for(None, OPENROUTER) == [{}]
    assert await asked_for(None, VERTEX_OPENAI) == [{}]


@pytest.mark.parametrize("spec", [OPENROUTER, VERTEX_OPENAI])
async def test_an_agent_says_otherwise_for_itself(spec):
    [asked] = await asked_for("high", spec, agent={"thinking": False})
    assert asked in ({"reasoning": {"effort": "none"}}, {"reasoning_effort": "none"})


async def test_a_fallback_thinks_as_much_as_the_model_it_replaces():
    first, second = await asked_for("high", VERTEX_OPENAI, OPENROUTER, refuse_first=True)
    assert first["reasoning_effort"] == second["reasoning"]["effort"] == "high"


@pytest.mark.parametrize("thinking", ["high", False])
def test_a_model_not_known_to_take_it_is_refused_when_it_is_built(thinking):
    llm = LLM(LLMSettings(model="x:y", gcp_project="p", thinking=thinking))
    with pytest.raises(ValueError, match="deepseek-v4.1-flash-maas"):
        llm.model("vertex-openai:deepseek-ai/deepseek-v4.1-flash-maas")


def test_gemini_gets_it_too_and_one_that_cannot_is_refused():
    from types import SimpleNamespace

    from meydan.llm import _takes_thinking

    llm = LLM(LLMSettings(model="x:y", gcp_project="p", thinking="low"))
    model = llm.model("vertex:gemini-3-flash-preview").wrapped
    assert model.settings["thinking"] == "low" and _takes_thinking(model)
    assert not _takes_thinking(SimpleNamespace(profile={}))


def test_thinking_is_read_from_the_environment_as_text(monkeypatch):
    for text, value in {"high": "high", "none": False, "false": False, "": None}.items():
        monkeypatch.setenv("MEYDAN_LLM_THINKING", text)
        assert LLMSettings(model="x:y").thinking == value
    for wrong in ("a lot", True, "xhigh"):  # the last two differ from provider to provider
        with pytest.raises(ValueError, match="thinking"):
            LLMSettings(model="x:y", thinking=wrong)
