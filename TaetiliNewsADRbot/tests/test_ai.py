import json

import httpx
import pytest

from bot.ai import AI, AIUnavailable
from bot.domain import now_utc


async def mock_ai(settings, store, handler):
    ai = AI(settings, store)
    await ai.client.aclose()
    ai.client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=settings.ai_base_url + "/"
    )
    return ai


async def test_extract_uses_requested_endpoint_and_model(settings, store, claim):
    def handler(request):
        assert str(request.url).endswith("/v1/chat/completions")
        assert json.loads(request.content)["model"] == "gpt-6.1-sol"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"claims": [claim.model_dump(mode="json")]}, ensure_ascii=False
                            )
                        }
                    }
                ]
            },
        )

    ai = await mock_ai(settings, store, handler)
    result = await ai.extract(claim.evidence, now_utc())
    assert len(result.claims) == 1
    await ai.close()


async def test_fabricated_evidence_dropped(settings, store, claim):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({"claims": [claim.model_dump(mode="json")]})
                        }
                    }
                ]
            },
        )

    ai = await mock_ai(settings, store, handler)
    assert not (await ai.extract("این یک شایعه دیگر است", now_utc())).claims
    await ai.close()


@pytest.mark.parametrize("status", [401, 404, 429, 500])
async def test_endpoint_failure_sanitized(settings, store, status):
    ai = await mock_ai(
        settings, store, lambda request: httpx.Response(status, text="secret provider payload")
    )
    with pytest.raises(AIUnavailable, match=f"http_{status}"):
        await ai.completion("system", "input")
    assert "secret" not in ai.last_error
    await ai.close()


async def test_invalid_json_fails_no_fabricated_fallback(settings, store):
    ai = await mock_ai(
        settings,
        store,
        lambda request: httpx.Response(
            200, json={"choices": [{"message": {"content": "not JSON"}}]}
        ),
    )
    with pytest.raises(AIUnavailable, match="invalid_extraction"):
        await ai.extract("تعطیلی", now_utc())
    await ai.close()
