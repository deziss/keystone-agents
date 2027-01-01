"""Media made for a person by providers: pictures, video, voice, music and sound. The person says yes to each request,
with what is sent and what it may cost, before anything leaves the server. A request is sent once: what it became is
held with its call, so that a run that goes on polls the job it began and never sends it again by itself."""

from __future__ import annotations

import asyncio
import base64
import re
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import ValidationError

from keystone.artifacts.kinds import File, Made
from keystone.core.errors import KeystoneError, Location, Problem
from keystone.core.holding import Shown, hold, refused
from keystone.core.project import Project, settings_of
from keystone.core.question import NO_SAID, agreed, without_yes
from keystone.core.results import Result
from keystone.core.run import RunContext
from keystone.core.words import phrase
from keystone.media.config import KindSettings, MediaConfig, ProviderSettings
from keystone.media.files import checked_address, fetched, sniffed
from keystone.media.kinds import (
    JOB,
    KINDS,
    NAME,
    PRICE_FIELDS,
    SHAPES,
    SIZES,
    WORDS,
    MediaError,
    Plan,
    check_against,
    converted,
    names_of,
)
from keystone.media.providers import Busy, FalService, Job, SpeechService, service_for

if TYPE_CHECKING:
    from keystone.agents import Keystone

POLL_SECONDS = 3.0
"""How often a job's status is asked."""
YES = phrase("Yes, make it")
NO = phrase("No, don't make it")


def _now() -> float:
    return time.monotonic()


@dataclass
class Request:
    """What the agent asked for: the arguments of `make_media`, as the tool reads them."""

    kind: str
    prompt: str
    title: str
    shape: str | None = None
    size: str | None = None
    seconds: int | None = None
    voice: str | None = None
    language: str | None = None
    from_picture: str | None = None
    revises: str | None = None


class Media:
    def __init__(self, keystone: Keystone, config: MediaConfig | Mapping[str, Any] | None = None, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        """`config`: the project's `media:` section unless given. `transport`: where providers are reached (tests)."""
        from keystone.media.tools import media_tool

        self.keystone = keystone
        self.config, self.given = settings_of(MediaConfig, "media", keystone.project, config)
        self.transport = transport
        self.services: dict[str, FalService | SpeechService] = {
            name: service_for(p, transport=transport) for name, p in self.config.providers.items() if working(p)}
        self.schemas: dict[str, dict[str, Any] | None] = {}
        keystone.services["media"] = self
        if self.offered():
            keystone.builder.defined_tools.setdefault(NAME, media_tool(self))
        keystone.builder.forget()

    def __bool__(self) -> bool:
        return self.keystone.features.media and bool(self.offered())

    def offered(self) -> list[str]:
        """The kinds that can be made: their provider has its key, or its address."""
        return offered_by(self.config)

    async def make(self, ctx: RunContext, key: str, request: Request) -> Shown:
        """The tool's answer. Nothing is sent before a yes; a request that was sent is never sent again."""
        try:
            prior = _prior(ctx, key)
            if prior is not None:
                return await self._resumed(ctx, key, prior)
            if ctx.incognito:
                raise MediaError("this chat is incognito: what is made is kept, so nothing is made here")
            if not ctx.thread_id:
                raise MediaError("files are kept for a chat, and this run has none")
            if ctx.alone:
                raise MediaError("nobody is there to say yes, and nothing is sent anywhere without one",
                                 fix="make it when the person is there")
            plan, service = await self._plan(ctx, request)
            estimate = await service.estimate(plan.model, plan.price_input)
            agrees, said = agreed(ctx, _question(plan, service, estimate), YES, NO, themselves=True,
                                  about={"kind": plan.kind, "service": plan.provider, "model": plan.model,
                                         "price": estimate})
            if not agrees:
                return refused(f"Nothing was made or sent. {without_yes(said, NO_SAID)}")
            return await self._send(ctx, key, plan, service, estimate)
        except KeystoneError as exc:  # a refusal of ours, or of the store (a picture that is not in this chat)
            return refused(f"Not made: {exc.advice}")
        except httpx.HTTPError as exc:
            return refused(f"Not made: the service could not be reached ({type(exc).__name__}), and nothing was sent.")

    # the checks, before anybody is asked

    async def _plan(self, ctx: RunContext, request: Request) -> tuple[Plan, FalService | SpeechService]:
        if request.kind not in KINDS:
            raise MediaError(f"'{request.kind}' is not a kind of media", fix=f"the kinds are {', '.join(KINDS)}")
        if request.kind not in self.offered():
            raise MediaError(f"there is no {request.kind} here: no provider has its key or address",
                             fix=f"the kinds that can be made are: {', '.join(self.offered()) or 'none'}")
        if not request.prompt.strip() or len(request.prompt) > WORDS:
            raise MediaError(f"the prompt may have 1 to {WORDS:,} characters")
        _only_taken(request)
        revises = _in_chat(ctx, request.revises).id if request.revises else None
        settings = self.config.kinds[request.kind]
        provider = self.config.providers[settings.provider]
        service = self.services[settings.provider]
        _range(request)
        if provider.kind == "openai":
            return _speech_plan(request, settings, revises), service
        model = settings.model
        if request.from_picture is not None:
            picked = {"picture": settings.edit_model, "video": settings.image_model}.get(request.kind)
            if picked is None:
                raise MediaError(f"a {request.kind} is not made from a picture here", fix="leave out `from_picture`")
            model = picked
        names = names_of(request.kind, provider.kind, settings.fields)
        fields, shown = _fal_fields(request, settings, names)
        if request.from_picture is not None:
            data_url = await self._picture_of(ctx, request.from_picture)
            fields[names["from_picture"]] = [data_url] if request.kind == "picture" else data_url
            shown["from picture"] = request.from_picture
        check_against(await self._schema(service, model) if isinstance(service, FalService) else None, fields)
        price = {names[k]: fields[names[k]] for k in PRICE_FIELDS if names.get(k) in fields}
        return Plan(kind=request.kind, provider=settings.provider, model=model, title=request.title,
                    prompt=request.prompt, input=fields, price_input=price, shown=shown, revises=revises), service

    async def _schema(self, service: FalService | SpeechService, model: str) -> dict[str, Any] | None:
        if not isinstance(service, FalService):
            return None
        if model not in self.schemas:
            self.schemas[model] = await service.schema(model)
        return self.schemas[model]

    async def _picture_of(self, ctx: RunContext, ref: str) -> str:
        """A picture made in this chat, as a data address: the one thing that is sent from the chat."""
        thread, store = str(ctx.thread_id), self.keystone.artifacts.store
        art_id = str(_in_chat(ctx, ref).args["artifact"])
        made = store.find(thread, art_id)
        if made.kind != "picture" or not made.files:
            raise MediaError(f"{ref} is not a picture made in this chat")
        data = store.file(thread, art_id, made.files[0].name).read_bytes()
        if len(data) > 20_000_000:
            raise MediaError("the picture is larger than 20,000,000 bytes")
        media_type = made.files[0].media_type
        return f"data:{media_type};base64,{base64.b64encode(data).decode('ascii')}"

    # sending and waiting

    async def _send(self, ctx: RunContext, key: str, plan: Plan, service: FalService | SpeechService,
                    estimate: str | None) -> Shown:
        await _record(ctx, key, plan, "sending", estimate)
        try:
            if isinstance(service, SpeechService):
                parts = await service.speak(plan.model, plan.prompt, plan.input["voice"], most=self.config.max_bytes)
                return _made(self, ctx, key, plan, estimate, b"".join(parts), None)
            job = await service.submit(plan.model, plan.input)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise MediaError(f"{plan.provider} could not be reached ({type(exc).__name__})") from exc
        except httpx.HTTPError as exc:
            raise MediaError(f"{plan.provider} did not answer ({type(exc).__name__}). The request may have arrived and "
                             "may be charged", fix="tell the person, and ask before you try again") from exc
        await _record(ctx, key, plan, "accepted", estimate, job=job)
        ctx.emit("media.accepted", kind=plan.kind, service=plan.provider, model=plan.model, job=job.request_id)
        return await self._finish(ctx, key, plan, service, job, estimate)

    async def _finish(self, ctx: RunContext, key: str, plan: Plan, service: FalService, job: Job,
                      estimate: str | None) -> Shown:
        """Wait for the job, keep what it made, or say why it isn't there yet. A stopped run cancels the job."""
        deadline = _now() + self.config.wait_seconds
        try:
            output = await self._wait(ctx, service, job, deadline)
            if output is not None:
                url = service.file_address(plan.kind, output)
                data = await fetched(url, self.config.providers[plan.provider].hosts, self.config.max_bytes,
                                     transport=self.transport)
                return _made(self, ctx, key, plan, estimate, data, job)
        except (MediaError, httpx.HTTPError) as exc:
            why = exc.message if isinstance(exc, MediaError) else f"its file did not come ({type(exc).__name__})"
            raise MediaError(f"{why}. This is the job {job.request_id} at {plan.provider}, which may be charged",
                             fix="tell the person, and ask before you try again") from exc
        except asyncio.CancelledError:
            with suppress(Exception):  # a job that can't be cancelled is said so by the provider, not by this run
                await service.cancel(job)
            ctx.emit("media.stopped", kind=plan.kind, service=plan.provider, job=job.request_id, reason="stopped")
            raise
        ctx.emit("media.stopped", kind=plan.kind, service=plan.provider, job=job.request_id, reason="waited")
        return refused(f"Not finished in {self.config.wait_seconds} seconds. The job {job.request_id} at "
                       f"{plan.provider} is still running and may be charged; it is not sent again by itself.")

    async def _wait(self, ctx: RunContext, service: FalService, job: Job, deadline: float) -> dict[str, Any] | None:
        last = None
        while True:
            try:
                status, error = await service.status(job)
                if error:
                    raise MediaError(f"the job failed: “{error}”")
                if status != last:
                    ctx.emit("media.progress", job=job.request_id, status=status)
                    last = status
                if status == "COMPLETED":
                    return await service.result(job)
            except (httpx.HTTPError, Busy):  # the job goes on while its service can't be asked: it is asked again
                pass
            if _now() >= deadline:
                return None
            await asyncio.sleep(POLL_SECONDS)

    async def _resumed(self, ctx: RunContext, key: str, prior: Any) -> Shown:
        """A request already sent, found again in a run that goes on: what it became, or its job polled."""
        state = prior.value["state"]
        if state == "made":
            return prior.value["said"], {}
        if state == "sending" or "request_id" not in prior.value:
            return refused("Not made again: the request may have been sent before the run stopped, and it is not sent "
                           "again by itself. Nothing is known to have been made.")
        plan = Plan(kind=prior.value["kind"], provider=prior.value["provider"], model=prior.value["model"],
                    title=prior.value["title"], prompt="", shown=dict(prior.value.get("shown") or {}),
                    revises=prior.value.get("revises"))
        service = self.services.get(plan.provider)
        if service is None or not isinstance(service, FalService):
            return refused("Not made again: the service of this job is not in use any more.")
        job = Job(request_id=prior.value["request_id"], status_url=prior.value["status_url"],
                  response_url=prior.value["response_url"], cancel_url=prior.value["cancel_url"])
        for address in (job.status_url, job.response_url, job.cancel_url):
            checked_address(address, ["queue.fal.run"])
        return await self._finish(ctx, key, plan, service, job, prior.value.get("price"))


def offered_by(config: MediaConfig) -> list[str]:
    return [kind for kind, s in config.kinds.items() if working(config.providers[s.provider])]


def offered_in(project: Project | None, media: Media | None) -> list[str]:
    """The kinds that can be made in a project: as its service says, or as its settings do where no server has made the
    service, as in `keystone check`. Settings that can't be read are told of by whoever reads them all."""
    if media is not None:
        return media.offered()
    try:
        return offered_by(settings_of(MediaConfig, "media", project)[0])
    except (KeystoneError, ValidationError):
        return []


def unoffered(agents: Mapping[str, Any], offered: bool) -> list[Problem]:
    """An agent that names the tool while no kind can be made: a warning, and the agent works without the tool."""
    if offered:
        return []
    return [Problem(code="media.unoffered", severity="warning", location=Location(path=f"agents.{name}.tools"),
                    message=f"{name}: {NAME} is not given, since no kind of media has its provider's key or address",
                    fix="add the key of a provider under `media.providers`")
            for name, spec in agents.items() if NAME in spec.tool_names()]


def working(settings: ProviderSettings) -> bool:
    """A provider with its key (fal) or its address (a speech server); an empty one is none."""
    if settings.kind == "fal":
        return bool(settings.api_key and settings.api_key.get_secret_value())
    return bool(settings.base_url)


def _only_taken(request: Request) -> None:
    visual = ("picture", "video")
    for name, given, kinds in (("shape", request.shape, visual), ("size", request.size, visual),
                               ("language", request.language, ("voice",)),
                               ("from_picture", request.from_picture, ("picture", "video"))):
        if given is not None and request.kind not in kinds:
            raise MediaError(f"a {request.kind} takes no `{name}`")
    if request.voice is not None and request.kind != "voice":
        raise MediaError(f"a {request.kind} takes no `voice`")


def _range(request: Request) -> None:
    """What a value may be, where the providers agree: a shape, a size, a length."""
    if request.shape is not None and request.shape not in SHAPES:
        raise MediaError(f"'{request.shape}' is not a shape", fix=f"the shapes are: {', '.join(SHAPES)}")
    if request.size is not None and request.size not in SIZES.get(request.kind, ()):
        raise MediaError(f"'{request.size}' is not a size of a {request.kind}",
                         fix=f"the sizes are: {', '.join(SIZES.get(request.kind, ()))}")
    if request.seconds is not None and not 1 <= request.seconds <= 600:
        raise MediaError("the length is whole seconds, from 1 to 600")
    if request.kind == "voice" and request.seconds is not None:
        raise MediaError("a voice has no length to give", fix="leave out `seconds`")


def _fal_fields(request: Request, settings: KindSettings,
                names: dict[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """The fields of a fal request in the model's own names, and what the person is shown of them."""
    fields: dict[str, Any] = {names["prompt"]: request.prompt}
    shown: dict[str, str] = {}
    if request.shape is not None:
        fields[names["shape"]] = request.shape
        shown["shape"] = request.shape
    if request.size is not None:
        fields[names["size"]] = request.size
        shown["size"] = request.size
    if request.seconds is not None:
        fields[names["seconds"]] = converted(names["seconds"], request.seconds)
        shown["length"] = f"{request.seconds} seconds"
    voice = request.voice or (settings.voice if request.kind == "voice" else None)
    if voice:
        fields[names["voice"]] = voice
        shown["voice"] = voice
    if request.language is not None:
        fields[names["language"]] = request.language
        shown["language"] = request.language
    return fields, shown


def _speech_plan(request: Request, settings: KindSettings, revises: str | None) -> Plan:
    """A voice from an OpenAI-compatible speech server: its own model, and the only kind it makes."""
    if request.kind != "voice":
        raise MediaError(f"the speech server makes voices only, not {request.kind}s")
    voice = request.voice or settings.voice
    if not voice:
        raise MediaError("a voice needs a `voice`", fix="name one, or set `voice:` of the kind")
    return Plan(kind="voice", provider=settings.provider, model=settings.model, title=request.title,
                prompt=request.prompt, input={"input": request.prompt, "voice": voice}, shown={"voice": voice},
                revises=revises)


def _question(plan: Plan, service: FalService | SpeechService, estimate: str | None) -> str:
    unknown = "fal did not say what it costs" if isinstance(service, FalService) else "not known for this server"
    lines = [f"Make a {plan.kind} with {plan.provider} ({plan.model})?",
             *(f"{name.capitalize()}: {value}" for name, value in plan.shown.items()),
             f"Price: {estimate or unknown}", "", "The whole prompt:", f"“{plan.prompt}”"]
    return "\n".join(lines)


def _prior(ctx: RunContext, key: str) -> Any:
    found = [r for r in ctx.results.all(JOB) if r.value.get("key") == key]
    return found[-1] if found else None


async def _record(ctx: RunContext, key: str, plan: Plan, state: str, estimate: str | None = None, *,
                  job: Job | None = None) -> None:
    """Hold what became of a request, and keep it at once: a run that another process goes on with reads it there. Kept
    with the tool's answer only, a crash while the job is waited for would lose it, and the job would be sent again."""
    value: dict[str, Any] = {"key": key, "state": state, "kind": plan.kind, "provider": plan.provider,
                             "model": plan.model, "title": plan.title, "shown": plan.shown, "price": estimate,
                             "revises": plan.revises}
    if job is not None:
        value |= job.model_dump()
    hold(ctx, value, kind=JOB, source="make_media")
    if ctx.keeper is not None:
        await ctx.keeper.save()


def _made(media: Media, ctx: RunContext, key: str, plan: Plan, estimate: str | None, data: bytes,
          job: Job | None) -> Shown:
    ext, media_type = sniffed(data, plan.kind)
    stem = re.sub(r"[^a-z0-9]+", "-", plan.title.lower()).strip("-")[:40] or plan.kind
    record = {"model": plan.model, "service": plan.provider, "price": estimate, "media_type": media_type}
    if plan.kind in ("picture", "video"):
        record["pixels"] = plan.shown.get("size") or plan.shown.get("shape") or "default"
    if "length" in plan.shown:
        record["seconds"] = plan.shown["length"]
    made = Made(title=plan.title, files=[File(name=f"{stem}.{ext}", data=data)], record=record,
                notes=[] if estimate else ["what it cost is not known"])
    held = media.keystone.artifacts.keep(
        ctx, made, plan.kind, revises=_in_chat(ctx, plan.revises) if plan.revises else None,
        in_chat=plan.kind == "picture", source=NAME)
    ctx.emit("media.made", kind=plan.kind, artifact=held.args["artifact"], service=plan.provider, model=plan.model,
             job=job.request_id if job else None)
    text = (f"Made a {plan.kind}, “{plan.title}” ({held.id}). It is in the chat, beside the answer. You have not seen "
            "or heard it: say what it was asked to show, not what it looks like.")
    _record_made(ctx, key, plan, text)
    return text, {}


def _record_made(ctx: RunContext, key: str, plan: Plan, said: str) -> None:
    value = {"key": key, "state": "made", "kind": plan.kind, "provider": plan.provider, "model": plan.model,
             "title": plan.title, "said": said}
    hold(ctx, value, kind=JOB, source="make_media")


def _in_chat(ctx: RunContext, ref: str) -> Result:
    """Something made in this chat, by the held result it is or by its own id."""
    for result in ctx.results.all("artifact"):
        if ref in (result.id, result.args.get("artifact")):
            return result
    raise MediaError(f"{ref} was not made in this chat")
