"""Pictures, video, voice, music and sound made by providers: a yes before anything is sent, one submit for one yes,
what a provider sends back checked, no key where people see, and nothing at all with no provider set up."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from langchain_core.messages import ToolMessage

from keystone.agents import Keystone
from keystone.agents.unattended import Unattended
from keystone.cli.check import project_problems
from keystone.core.events import subscribe
from keystone.core.principal import Principal
from keystone.core.results import utcnow
from keystone.core.specs import Worker
from keystone.media import Media, book, providers
from keystone.media.book import Request
from keystone.media.config import ProviderSettings
from keystone.media.kinds import MediaError, Plan, check_against
from keystone.models.scripted import ScriptedChatModel, call

ANA = Principal(user_id="ana")
KEY = "secret-key-123"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
MP3 = b"ID3" + b"0" * 64
CONFIG: dict[str, Any] = {
    "providers": {"fal": {"kind": "fal", "api_key": KEY},
                  "voice": {"kind": "openai", "base_url": "http://speech.test/v1", "api_key": KEY}},
    "kinds": {"picture": {"provider": "fal", "model": "fal-ai/nano/pic", "edit_model": "fal-ai/nano/edit"},
              "voice": {"provider": "voice", "model": "tts-1", "voice": "alloy"}},
    "wait_seconds": 10,
}


class FakeFal:
    """fal's queue, its pricing and models routes, and the host that keeps the files. Everything it is sent is noted."""

    def __init__(self) -> None:
        self.posted: list[tuple[str, dict[str, Any]]] = []
        self.fetched: list[str] = []
        self.cancelled: list[str] = []
        self.status_calls = 0
        self.statuses: list[str] = ["COMPLETED"]
        self.error: str | None = None
        self.price: httpx.Response | None = None
        self.output_url = "https://v3.fal.media/files/fox.png"
        self.body: bytes = PNG
        self.download_status = 200

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.startswith("https://queue.fal.run/"):
            self.posted.append((url, json.loads(request.content or b"{}")))
            return httpx.Response(200, json={"request_id": "r1", "status_url": "https://queue.fal.run/x/r1/status",
                                             "response_url": "https://queue.fal.run/x/r1",
                                             "cancel_url": "https://queue.fal.run/x/r1/cancel"})
        if url.startswith("https://queue.fal.run/x/r1/status"):
            self.status_calls += 1
            state = self.statuses[min(self.status_calls - 1, len(self.statuses) - 1)]
            return httpx.Response(200, json={"status": state, "error": self.error})
        if url == "https://queue.fal.run/x/r1" and request.method == "GET":
            return httpx.Response(200, json={"images": [{"url": self.output_url}]})
        if url.endswith("/cancel"):
            self.cancelled.append("r1")
            return httpx.Response(200, json={})
        if url.startswith("https://api.fal.ai/v1/models/pricing/estimate"):
            return self.price or httpx.Response(200, json={"cost_total": "0.04"})
        if url.startswith("https://api.fal.ai/v1/models?"):
            props = {"prompt": {}, "aspect_ratio": {"enum": ["1:1", "16:9"]}, "resolution": {"enum": ["1K", "2K"]},
                     "image_urls": {}}
            return httpx.Response(200, json={"models": [{"openapi": {"components": {"schemas": {
                "NanoInput": {"properties": props}}}}}]})
        self.fetched.append(url)
        moved = {"location": "https://elsewhere.example/x"} if self.download_status >= 300 else {}
        return httpx.Response(self.download_status, content=self.body, headers=moved)


class FakeSpeech:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.auth: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(request.content))
        self.auth.append(request.headers["authorization"])
        return httpx.Response(200, content=MP3)


def desk(tmp_path: Any, *script: Any, config: dict[str, Any] | None = None, fal: FakeFal | None = None,
         speech: FakeSpeech | None = None) -> tuple[Keystone, Media, FakeFal, FakeSpeech, ScriptedChatModel]:
    fal, speech = fal or FakeFal(), speech or FakeSpeech()
    model = ScriptedChatModel(script=list(script))
    keystone = Keystone([Worker(name="desk", description="d", report="text", tools=["make_media"])],
                        models={"main": model}, entry="desk", root=tmp_path)
    def route(request: httpx.Request) -> httpx.Response:
        return speech.handle(request) if str(request.url).startswith("http://speech.test") else fal.handle(request)

    transport = httpx.MockTransport(route)
    media = Media(keystone, config or CONFIG, transport=transport)
    return keystone, media, fal, speech, model


async def _sent(media: Media, ctx: Any, key: str, plan: Plan) -> str:
    """What the tool would answer once the person said yes: as `make` answers a refusal."""
    try:
        text, _ = await media._send(ctx, key, plan, media.services["fal"], None)
    except MediaError as exc:
        return f"Not made: {exc.advice}"
    return text


def answers(model: ScriptedChatModel, name: str) -> list[str]:
    return [str(m.content) for seen in model.seen for m in seen if isinstance(m, ToolMessage) and m.name == name]


PICTURE = {"kind": "picture", "prompt": "a fox in snow", "title": "Fox", "shape": "16:9"}


async def test_a_yes_makes_the_picture_once_and_the_agent_is_not_told_it_saw_it(tmp_path: Any) -> None:
    keystone, media, fal, _, model = desk(tmp_path, call("make_media", **PICTURE), "Here it is.")
    asked = await keystone.ask("A fox, please", agent="desk", user=ANA, thread_id="t")
    assert asked.waiting
    question = str(asked.waiting[0]["question"])
    assert "a fox in snow" in question
    assert "fal-ai/nano/pic" in question
    assert "$0.04" in question
    await keystone.resume("Yes, make it", thread_id="t", user=ANA)
    assert [body["prompt"] for _, body in fal.posted] == ["a fox in snow"]
    [art] = media.keystone.artifacts.store.list("t")
    assert (art.kind, art.title, art.in_chat, art.record["service"]) == ("picture", "Fox", True, "fal")
    assert "You have not seen or heard it" in answers(model, "make_media")[0]


async def test_a_no_sends_nothing(tmp_path: Any) -> None:
    keystone, _, fal, _, model = desk(tmp_path, call("make_media", **PICTURE), "Understood.")
    await keystone.ask("A fox", agent="desk", user=ANA, thread_id="t")
    await keystone.resume("No, don't make it", thread_id="t", user=ANA)
    assert fal.posted == []
    assert "Nothing was made or sent" in answers(model, "make_media")[0]


async def test_nobody_there_is_refused_and_nothing_is_sent(tmp_path: Any) -> None:
    keystone, media, fal, _, _ = desk(tmp_path)
    ctx = Unattended(since=utcnow(), asks=False).apply(keystone.context(ANA, thread_id="t"))
    text, _ = await media.make(ctx, "k0", Request(**PICTURE))
    assert text.startswith("Not made")
    assert "nobody is there" in text
    assert fal.posted == []


async def test_a_wrong_argument_is_said_before_anybody_is_asked(tmp_path: Any) -> None:
    keystone, media, fal, _, _ = desk(tmp_path)
    ctx = keystone.context(ANA, thread_id="t")
    text, _ = await media.make(ctx, "k1", Request(**{**PICTURE, "size": "8K"}))
    assert text.startswith("Not made")
    assert "'8K' is not a size" in text
    text, _ = await media.make(ctx, "k2", Request(kind="voice", prompt="hi", title="Hi", seconds=3))
    assert "no length" in text
    assert fal.posted == []


async def test_a_job_that_fails_makes_nothing(tmp_path: Any) -> None:
    fal = FakeFal()
    fal.statuses, fal.error = ["COMPLETED"], "quota exceeded"
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    ctx = keystone.context(ANA, thread_id="t")
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox",
                input={"prompt": "a fox"})
    text = await _sent(media, ctx, "k3", plan)
    assert text.startswith("Not made")
    assert "quota exceeded" in text
    assert media.keystone.artifacts.store.list(str(ctx.thread_id or ctx.run_id)) == []


async def test_a_job_that_runs_too_long_is_left_running_and_said_so(tmp_path: Any,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    fal = FakeFal()
    fal.statuses = ["IN_QUEUE"]
    clock = iter(range(0, 1000, 20))
    monkeypatch.setattr(book, "_now", lambda: float(next(clock)))
    monkeypatch.setattr(book, "POLL_SECONDS", 0.0)
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox",
                input={"prompt": "a fox"})
    text = await _sent(media, keystone.context(ANA, thread_id="t"), "k4", plan)
    assert "Not finished in 10 seconds" in text
    assert "r1" in text
    assert "may be charged" in text
    assert fal.cancelled == []


async def test_a_stopped_run_cancels_the_job(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fal = FakeFal()
    fal.statuses = ["IN_QUEUE"]
    monkeypatch.setattr(book, "POLL_SECONDS", 0.01)
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox",
                input={"prompt": "a fox"})
    ctx = keystone.context(ANA, thread_id="t")
    task = asyncio.ensure_future(media._send(ctx, "k5", plan, media.services["fal"], None))
    for _ in range(500):  # until the job has been asked for its status twice
        if fal.status_calls >= 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fal.cancelled == ["r1"]


async def test_a_result_at_another_address_is_not_fetched(tmp_path: Any) -> None:
    fal = FakeFal()
    fal.output_url = "https://evil.example/fox.png"
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox", input={})
    text = await _sent(media, keystone.context(ANA, thread_id="t"), "k6", plan)
    assert text.startswith("Not made")
    assert "not its own" in text
    assert fal.fetched == []


async def test_a_redirect_is_not_followed(tmp_path: Any) -> None:
    fal = FakeFal()
    fal.download_status = 302
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox", input={})
    text = await _sent(media, keystone.context(ANA, thread_id="t"), "k7", plan)
    assert "redirects are not followed" in text
    assert fal.fetched == ["https://v3.fal.media/files/fox.png"]


async def test_a_result_too_large_or_of_another_type_is_refused(tmp_path: Any) -> None:
    fal = FakeFal()
    fal.body = PNG * 50
    small = {**CONFIG, "max_bytes": 100}
    keystone, media, _, _, _ = desk(tmp_path, fal=fal, config=small)
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox", input={})
    text = await _sent(media, keystone.context(ANA, thread_id="t"), "k8", plan)
    assert "larger than 100 bytes" in text
    fal.body = b"<html><script>alert(1)</script></html>"
    text = await _sent(media, keystone.context(ANA, thread_id="t"), "k9", plan)
    assert "is not a picture file" in text


async def test_a_missing_price_is_said_as_missing(tmp_path: Any) -> None:
    fal = FakeFal()
    fal.price = httpx.Response(404, json={"detail": "no price here"})
    keystone, _, _, _, _model = desk(tmp_path, call("make_media", **PICTURE), "Fine.", fal=fal)
    asked = await keystone.ask("A fox", agent="desk", user=ANA, thread_id="t")
    assert "fal did not say what it costs" in str(asked.waiting[0]["question"])


async def test_a_resumed_run_polls_the_job_it_began_and_never_submits_again(tmp_path: Any,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(book, "POLL_SECONDS", 0.0)
    fal = FakeFal()
    fal.statuses = ["IN_QUEUE", "COMPLETED"]
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    ctx = keystone.context(ANA, thread_id="t")
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox",
                input={"prompt": "a fox"})
    job = book.Job(request_id="r1", status_url="https://queue.fal.run/x/r1/status",
                   response_url="https://queue.fal.run/x/r1", cancel_url="https://queue.fal.run/x/r1/cancel")
    await book._record(ctx, "k10", plan, "accepted", job=job)  # what a run left behind when it stopped after the submit
    said = await media.make(ctx, "k10", Request(**PICTURE))
    assert said[0].startswith("Made a picture"), said
    assert fal.posted == [], "a job that was accepted is polled, never submitted again"
    again = await media.make(ctx, "k10", Request(**PICTURE))
    assert again[0] == said[0]
    assert fal.posted == []


async def test_a_request_that_may_have_been_sent_is_not_sent_again(tmp_path: Any) -> None:
    keystone, media, fal, _, _ = desk(tmp_path)
    ctx = keystone.context(ANA, thread_id="t")
    plan = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox", input={})
    await book._record(ctx, "k11", plan, "sending")
    text, _ = await media.make(ctx, "k11", Request(**PICTURE))
    assert text.startswith("Not made again")
    assert fal.posted == []


async def test_a_voice_comes_from_the_speech_server_with_its_key(tmp_path: Any) -> None:
    speech = FakeSpeech()
    keystone, media, _fal, _, _model = desk(tmp_path, call("make_media", kind="voice", prompt="Hello there.",
                                                         title="Greeting"), "Said.", speech=speech)
    asked = await keystone.ask("Say hello", agent="desk", user=ANA, thread_id="t")
    assert "not known for this server" in str(asked.waiting[0]["question"])
    await keystone.resume("Yes, make it", thread_id="t", user=ANA)
    assert speech.sent == [{"model": "tts-1", "input": "Hello there.", "voice": "alloy", "response_format": "mp3"}]
    assert speech.auth == [f"Bearer {KEY}"]
    [art] = media.keystone.artifacts.store.list("t")
    assert (art.kind, art.files[0].media_type) == ("voice", "audio/mpeg")


async def test_without_a_key_nothing_is_offered_and_the_agent_still_loads(tmp_path: Any) -> None:
    config = {"providers": {"fal": {"kind": "fal"}}, "kinds": {"picture": {"provider": "fal", "model": "m"}}}
    keystone, media, _, _, _ = desk(tmp_path, config=config)
    assert media.offered() == []
    assert "make_media" not in keystone.builder.defined_tools
    assert not media
    assert any(p.code == "media.unoffered" and p.severity == "warning" for p in keystone.problems())
    assert not [p for p in keystone.problems() if p.severity == "error" and "make_media" in p.message]


@pytest.mark.parametrize(("key", "kinds", "codes"), [
    ("abc", "picture", []), ("", "picture", ["media.unoffered"]),
    ("abc", "film", ["config.invalid", "media.unoffered"])])
def test_the_check_of_a_project_knows_what_is_offered(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, key: str,
                                                      kinds: str, codes: list[str]) -> None:
    """`keystone check` makes no server, and so no service."""
    monkeypatch.setenv("FAL_KEY_HERE", key)
    (tmp_path / "keystone.yaml").write_text(f"""version: 1
default_model: main
models: {{main: {{provider: openai, model: x, api_key: "env:NO_SUCH_KEY:-none"}}}}
agents: {{desk: {{kind: worker, description: d, prompt: p, report: text, tools: [make_media]}}}}
entry: [desk]
media:
  providers: {{fal: {{kind: fal, api_key: "env:FAL_KEY_HERE"}}}}
  kinds: {{{kinds}: {{provider: fal, model: m}}}}
""")
    _, problems = project_problems(tmp_path)
    assert [p.code for p in problems] == codes


async def test_the_key_is_in_no_event_and_no_repr(tmp_path: Any) -> None:
    seen: list[str] = []
    unsubscribe = subscribe(lambda event: seen.append(repr(event)))
    try:
        keystone, media, _, _, _ = desk(tmp_path, call("make_media", **PICTURE), "Fine.")
        await keystone.ask("A fox", agent="desk", user=ANA, thread_id="t")
        await keystone.resume("Yes, make it", thread_id="t", user=ANA)
    finally:
        unsubscribe()
    text = " ".join(seen) + repr(media.config) + repr(media.services["fal"].settings)
    assert KEY not in text
    assert any("media.made" in s for s in seen)


def test_the_sniffing_takes_the_first_bytes_only() -> None:
    from keystone.media.files import sniffed

    assert sniffed(PNG, "picture") == ("png", "image/png")
    assert sniffed(b"OggS" + b"0" * 12, "sound") == ("ogg", "audio/ogg")
    with pytest.raises(Exception, match="not a picture file"):
        sniffed(MP3, "picture")


def test_a_long_text_is_cut_at_sentence_ends() -> None:
    from keystone.media.providers import WORDS_PER_SPEECH, _parts

    parts = _parts("One sentence here. " * 400)
    assert len(parts) > 1
    assert all(len(p) <= WORDS_PER_SPEECH for p in parts)
    assert all(p.endswith(".") for p in parts)


def _unused(*_: Callable[..., Any]) -> None:
    return None


async def test_the_tool_is_given_only_where_a_kind_can_be_made(tmp_path: Any) -> None:
    keystone, _, _, _, _ = desk(tmp_path)
    given = [t.name for t in keystone.builder.tools_for(keystone.agents["desk"])]
    assert "make_media" in given
    unkeyed = {"providers": {"fal": {"kind": "fal"}}, "kinds": {"picture": {"provider": "fal", "model": "m"}}}
    keystone, _, _, _, _ = desk(tmp_path / "unkeyed", config=unkeyed)
    assert "make_media" not in [t.name for t in keystone.builder.tools_for(keystone.agents["desk"])]


async def test_a_picture_to_start_from_that_is_not_in_the_chat_is_refused_not_raised(tmp_path: Any) -> None:
    keystone, media, fal, _, _ = desk(tmp_path)
    text, _ = await media.make(keystone.context(ANA, thread_id="t"), "k12",
                               Request(**{**PICTURE, "from_picture": "art9"}))
    assert text.startswith("Not made")
    assert fal.posted == []


FOX = Plan(kind="picture", provider="fal", model="fal-ai/nano/pic", title="Fox", prompt="a fox",
           input={"prompt": "a fox"})


async def test_what_became_of_a_request_is_kept_before_it_is_sent_and_before_it_is_waited_for(tmp_path: Any) -> None:
    fal = FakeFal()
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    ctx = keystone.context(ANA, thread_id="t")
    saved: list[tuple[list[str], int, int]] = []

    class Keeper:
        async def save(self) -> None:
            saved.append(([r.value["state"] for r in ctx.results.all("media_job")], len(fal.posted), fal.status_calls))

    ctx.keeper = Keeper()  # type: ignore[assignment]
    await _sent(media, ctx, "k20", FOX)
    assert saved[0] == (["sending"], 0, 0), "kept before the request leaves"
    assert saved[1] == (["sending", "accepted"], 1, 0), "and with its job before the wait, which a crash may end"


async def test_a_job_is_asked_for_again_when_its_service_is_away_for_a_moment(tmp_path: Any,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(book, "POLL_SECONDS", 0.0)
    fal, asked = FakeFal(), 0
    plain = fal.handle

    def shaky(request: httpx.Request) -> httpx.Response:
        nonlocal asked
        if request.url.path.endswith("/status"):
            asked += 1
            if asked == 1:
                raise httpx.ReadTimeout("slow", request=request)
            if asked == 2:
                return httpx.Response(503, text="busy")
        return plain(request)

    monkeypatch.setattr(fal, "handle", shaky)
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    assert (await _sent(media, keystone.context(ANA, thread_id="t"), "k21", FOX)).startswith("Made a picture")
    assert (asked, len(fal.posted)) == (3, 1)


async def test_a_failure_after_the_job_was_taken_names_the_job_and_that_it_may_cost(tmp_path: Any) -> None:
    fal = FakeFal()
    fal.body = b"not a picture"
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    text = await _sent(media, keystone.context(ANA, thread_id="t"), "k22", FOX)
    assert "the job r1 at fal, which may be charged" in text
    assert "ask before you try again" in text


@pytest.mark.parametrize(("error", "said"), [(httpx.ConnectError("no"), "could not be reached"),
                                             (httpx.ReadTimeout("slow"), "may be charged")])
async def test_a_request_without_an_answer_says_whether_it_may_have_arrived(
        tmp_path: Any, monkeypatch: pytest.MonkeyPatch, error: httpx.HTTPError, said: str) -> None:
    fal = FakeFal()

    def away(request: httpx.Request) -> httpx.Response:
        raise error

    monkeypatch.setattr(fal, "handle", away)
    keystone, media, _, _, _ = desk(tmp_path, fal=fal)
    assert said in await _sent(media, keystone.context(ANA, thread_id="t"), "k23", FOX)


async def test_a_new_one_takes_the_place_of_the_one_it_revises(tmp_path: Any) -> None:
    keystone, media, _, _, model = desk(
        tmp_path, call("make_media", **PICTURE), call("make_media", **PICTURE, revises="art1"), "Done.")
    await keystone.ask("A fox", agent="desk", user=ANA, thread_id="t")
    await keystone.resume("Yes, make it", thread_id="t", user=ANA)
    await keystone.resume("Yes, make it", thread_id="t", user=ANA)
    first, second = sorted(media.keystone.artifacts.store.list("t"), key=lambda a: a.revises is not None)
    assert second.revises == first.id
    assert all("Made a picture" in said for said in answers(model, "make_media"))


async def test_the_chat_is_told_of_the_file_and_the_answer_hands_it_over(tmp_path: Any) -> None:
    seen: list[dict[str, Any]] = []
    keystone, media, _, _, _ = desk(tmp_path, call("make_media", **PICTURE), "Here it is.")
    unsubscribe = subscribe(lambda event: seen.append(event.data) if event.type == "artifact.made" else None)
    try:
        await keystone.ask("A fox", agent="desk", user=ANA, thread_id="t")
        reply = await keystone.resume("Yes, make it", thread_id="t", user=ANA)
    finally:
        unsubscribe()
    [art] = media.keystone.artifacts.store.list("t")
    assert [told["artifact"]["id"] for told in seen] == [art.id]
    assert [(a["id"], a["kind"]) for a in reply.data["artifacts"]] == [(art.id, "picture")]


async def test_only_a_picture_of_this_chat_may_be_started_from(tmp_path: Any) -> None:
    keystone, media, _, _, _ = desk(tmp_path)
    ctx = keystone.context(ANA, thread_id="t")
    table = await keystone.artifacts.deliver(ctx, "Prices", {"prices.csv": b"a,b"})
    text, _ = await media.make(ctx, "k30", Request(**{**PICTURE, "from_picture": table.id}))
    assert "is not a picture made in this chat" in text
    assert (await _sent(media, ctx, "k31", FOX)).startswith("Made a picture")
    fox = ctx.results.all("artifact")[-1]
    plan, _ = await media._plan(ctx, Request(**{**PICTURE, "from_picture": fox.id}))
    assert plan.model == "fal-ai/nano/edit"
    assert plan.input["image_urls"][0].startswith("data:image/png;base64,")


async def test_a_run_without_a_chat_makes_nothing_since_nothing_could_be_kept(tmp_path: Any) -> None:
    keystone, media, fal, _, _ = desk(tmp_path)
    text, _ = await media.make(keystone.context(ANA), "k32", Request(**PICTURE))
    assert "files are kept for a chat" in text
    assert fal.posted == []


def test_a_value_out_of_the_models_range_is_said() -> None:
    schema = {"properties": {"duration": {"type": "integer", "minimum": 3, "maximum": 30}}}
    check_against(schema, {"duration": 30})
    with pytest.raises(MediaError, match="31 is out of range for 'duration'"):
        check_against(schema, {"duration": 31})


async def test_a_speech_server_may_be_on_a_private_network(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[dict[str, Any]] = []
    plain = providers.client

    def noted(**kwargs: Any) -> httpx.AsyncClient:
        made.append(kwargs)
        return plain(**{**kwargs, "transport": httpx.MockTransport(lambda _: httpx.Response(200, content=MP3))})

    monkeypatch.setattr(providers, "client", noted)
    service = providers.SpeechService(ProviderSettings(kind="openai", base_url="http://10.0.0.5:8000/v1"))
    assert await service.speak("tts-1", "Hello.", "alloy", most=1000) == [MP3]
    assert not made[0].get("guard")
    assert made[0]["headers"] == {}, "without a key no empty one is sent"
    with pytest.raises(MediaError, match="larger than 10 bytes"):
        await service.speak("tts-1", "Hello.", "alloy", most=10)
