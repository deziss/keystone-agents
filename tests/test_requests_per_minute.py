"""`requests_per_minute`: a server or key that refuses more calls a minute. One limiter is shared by the models that use
the same server and key; it is in the model, not its config, so the config still dumps to JSON."""

import time
from typing import Any

import pytest
from langchain_core.rate_limiters import InMemoryRateLimiter

from keystone.judges.asking import mark_of
from keystone.models import factory
from keystone.models.config import ModelConfig
from keystone.models.factory import ConfiguredModels
from keystone.models.scripted import ScriptedChatModel

SERVER = "http://models.test/v1"


def served(rpm: int | None = None, key: str = "key-a", server: str = SERVER, **more: Any) -> dict[str, Any]:
    return {"model": "small", "base_url": server, "api_key": key, "requests_per_minute": rpm, **more}


@pytest.fixture
def fake_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Models that answer from a script, so that no server is needed."""
    def build(config: ModelConfig, effort: Any = None) -> ScriptedChatModel:
        return ScriptedChatModel(script=["ok"] * 50)
    monkeypatch.setattr(factory, "build_model", build)


def test_models_on_one_server_and_key_share_a_limiter(fake_models: None) -> None:
    models = ConfiguredModels({"a": served(600), "b": served(None, **{"model": "other"})})
    plain = models.get("a")
    high = models.get("a", effort="high")
    other = models.get("b")
    assert isinstance(plain.rate_limiter, InMemoryRateLimiter)
    assert high.rate_limiter is plain.rate_limiter is other.rate_limiter
    assert plain.rate_limiter.requests_per_second == 10
    assert plain.rate_limiter.max_bucket_size == 10


def test_the_smallest_limit_of_the_group_counts(fake_models: None) -> None:
    models = ConfiguredModels({"a": served(600), "b": served(300, model="other"), "c": served(None, model="third")})
    assert models.get("a").rate_limiter is models.get("c").rate_limiter
    assert models.get("a").rate_limiter.requests_per_second == 5


def test_another_key_gets_its_own_limiter(fake_models: None) -> None:
    models = ConfiguredModels({"a": served(600), "b": served(600, key="key-b")})
    assert models.get("a").rate_limiter is not models.get("b").rate_limiter


def test_no_limit_without_the_setting(fake_models: None) -> None:
    models = ConfiguredModels({"a": served(None)})
    assert models.get("a").rate_limiter is None


def test_an_empty_value_is_no_limit() -> None:
    assert ModelConfig.model_validate(served("")).requests_per_minute is None
    assert ModelConfig.model_validate(served("600")).requests_per_minute == 600


async def test_calls_are_slowed(fake_models: None) -> None:
    model = ConfiguredModels({"a": served(300)}).get("a")  # 5 a second, a bucket of 5
    started = time.monotonic()
    for _ in range(6):
        await model.ainvoke("hello")
    assert time.monotonic() - started >= 1.0  # six calls need six turns, the first after 0.2 s


def test_each_request_takes_one_turn(fake_models: None, monkeypatch: pytest.MonkeyPatch) -> None:
    taken: list[str] = []
    waits = InMemoryRateLimiter.acquire
    monkeypatch.setattr(InMemoryRateLimiter, "acquire",
                        lambda self, **kw: (taken.append("sync"), waits(self, **kw))[1])
    model = ConfiguredModels({"a": served(6000)}).get("a")  # 100 a second: no real wait
    model.invoke("hello")
    assert taken == ["sync"]
    list(model.stream("hello"))
    assert taken == ["sync", "sync"]


def test_the_judge_fingerprint_ignores_the_limit(fake_models: None) -> None:
    with_limit = ConfiguredModels({"a": served(600)})
    without = ConfiguredModels({"a": served(None)})
    assert mark_of(with_limit, "a", "words") == mark_of(without, "a", "words")
