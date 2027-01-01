"""The services that make media. Each is one class with the same few methods; a new service is one more class, added
to `PROVIDERS`. What it sends and gets back is checked here; its errors are shortened and are data, never orders."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx
from pydantic import BaseModel

from keystone.core.http import client
from keystone.media.config import ProviderSettings
from keystone.media.kinds import RESULT, MediaError

QUEUE = "https://queue.fal.run/"
"""Where fal keeps its queue; a job's addresses must be on it."""
PRICING = "https://api.fal.ai/v1/models/pricing/estimate"
MODELS = "https://api.fal.ai/v1/models"
WORDS_PER_SPEECH = 4_096
"""What one request of an OpenAI-compatible speech server takes, in characters."""
MOST_SPEECH_PARTS = 10
SHORTEST = 200
"""How much of a provider's error text is shown; the rest is not."""


def shortened(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= SHORTEST else text[:SHORTEST] + "…"


class Job(BaseModel):
    request_id: str
    status_url: str
    response_url: str
    cancel_url: str


class FalService:
    """fal.ai: a queue. A job is submitted once, waited for by its status, and its answer fetched from its address."""

    name = "fal"

    def __init__(self, settings: ProviderSettings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.transport = transport

    def _http(self, *, retries: int = 1) -> httpx.AsyncClient:
        key = self.settings.api_key.get_secret_value() if self.settings.api_key else ""
        return client(timeout=60.0, retries=retries, guard=self.transport is None, transport=self.transport,
                      follow=False, headers={"Authorization": f"Key {key}"})

    def _answer(self, response: httpx.Response) -> Any:
        if response.status_code >= 300:
            raise MediaError(f"the service answered {response.status_code}: “{shortened(response.text)}”")
        return response.json()

    async def estimate(self, endpoint: str, price_input: dict[str, Any]) -> str | None:
        """fal's advice on what the job costs, in dollars; None when it doesn't say. It gets the price fields only."""
        try:
            async with self._http() as http:
                found = self._answer(await http.post(PRICING, json={"items": [
                    {"endpoint_id": endpoint, "input": price_input}]}))
        except (httpx.HTTPError, MediaError, ValueError):
            return None
        cost = found.get("cost_total") if isinstance(found, dict) else None
        return f"${cost} (fal's estimate)" if cost is not None else None

    async def schema(self, endpoint: str) -> dict[str, Any] | None:
        """The model's input schema from fal's public list of models; None when it can't be had."""
        try:
            async with client(timeout=30.0, guard=self.transport is None, transport=self.transport) as http:
                found = self._answer(await http.get(MODELS, params={"endpoint_id": endpoint,
                                                                   "expand": "openapi-3.0"}))
        except (httpx.HTTPError, MediaError, ValueError):
            return None
        schemas = (((found.get("models") or [{}])[0].get("openapi") or {}).get("components") or {}).get("schemas") or {}
        return next((s for n, s in schemas.items() if n.endswith("Input")), None)

    async def submit(self, endpoint: str, fields: dict[str, Any]) -> Job:
        """Queue the job. Sent once: a failed submit is not retried, so that nothing is paid twice."""
        headers = {"X-Fal-Object-Lifecycle-Preference": json.dumps({"expiration_duration_seconds": 3600}),
                   "X-Fal-Store-IO": "0", "X-Fal-No-Retry": "1"}
        async with self._http(retries=0) as http:
            found = self._answer(await http.post(QUEUE + endpoint, json=fields, headers=headers))
        job = Job(request_id=str(found["request_id"]), status_url=str(found["status_url"]),
                  response_url=str(found["response_url"]), cancel_url=str(found["cancel_url"]))
        for address in (job.status_url, job.response_url, job.cancel_url):
            if not address.startswith(QUEUE):
                raise MediaError("the service gave an address that is not its own, so the job can't be followed")
        return job

    async def status(self, job: Job) -> tuple[str, str | None]:
        async with self._http() as http:
            found = self._answer(await http.get(job.status_url))
        return str(found.get("status")), (shortened(found["error"]) if found.get("error") else None)

    async def result(self, job: Job) -> dict[str, Any]:
        async with self._http() as http:
            return dict(self._answer(await http.get(job.response_url)))

    async def cancel(self, job: Job) -> None:
        async with self._http() as http:
            await http.put(job.cancel_url)

    def file_address(self, kind: str, output: dict[str, Any]) -> str:
        """Where the file of a kind's answer is, by the answer's own place for it."""
        node: Any = output
        for step in RESULT[kind]:
            try:
                node = node[step]
            except (KeyError, IndexError, TypeError) as exc:
                raise MediaError("the answer has no file in it") from exc
        if not isinstance(node, str):
            raise MediaError("the answer has no address for its file")
        return node


class SpeechService:
    """An OpenAI-compatible speech server: text in, mp3 out, at most 4,096 characters a request."""

    name = "openai"

    def __init__(self, settings: ProviderSettings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.transport = transport

    async def estimate(self, endpoint: str, price_input: dict[str, Any]) -> str | None:
        return None  # the brief: the price of such a server is unknown, and it is said so

    async def speak(self, model: str, text: str, voice: str, *, most: int) -> list[bytes]:
        """One file for each part of the text, cut at sentence ends. Each part is one request."""
        key = self.settings.api_key.get_secret_value() if self.settings.api_key else ""
        parts = _parts(text)
        if len(parts) > MOST_SPEECH_PARTS:
            raise MediaError(f"the text needs {len(parts)} parts of {WORDS_PER_SPEECH:,} characters; the most is "
                             f"{MOST_SPEECH_PARTS}", fix="make it shorter, or in several pieces")
        made: list[bytes] = []
        base = (self.settings.base_url or "").rstrip("/")
        async with client(timeout=120.0, retries=0, guard=self.transport is None, transport=self.transport,
                          follow=False, headers={"Authorization": f"Bearer {key}"}) as http:
            for part in parts:
                async with http.stream("POST", f"{base}/audio/speech", json={
                        "model": model, "input": part, "voice": voice, "response_format": "mp3"}) as response:
                    if response.status_code >= 300:
                        body = (await response.aread()).decode("utf-8", "replace")
                        raise MediaError(f"the speech server answered {response.status_code}: “{shortened(body)}”")
                    made.append(bytes(await asyncio.wait_for(response.aread(), 120.0)))
                    if sum(map(len, made)) > most:
                        raise MediaError(f"the audio is larger than {most:,} bytes")
        return made


def _parts(text: str) -> list[str]:
    """The text cut into pieces of at most 4,096 characters, at sentence ends where it can be."""
    parts: list[str] = []
    current = ""
    for piece in re.split(r"(?<=[.!?])\s+", text.strip()):
        sentence = piece
        while len(sentence) > WORDS_PER_SPEECH:
            cut = sentence.rfind(" ", 0, WORDS_PER_SPEECH)
            cut = cut if cut > 0 else WORDS_PER_SPEECH
            if current:
                parts.append(current)
                current = ""
            parts.append(sentence[:cut])
            sentence = sentence[cut:].lstrip()
        if current and len(current) + 1 + len(sentence) > WORDS_PER_SPEECH:
            parts.append(current)
            current = ""
        current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


PROVIDERS: dict[str, type[FalService] | type[SpeechService]] = {"fal": FalService, "openai": SpeechService}
"""Each kind of service a provider can be, by the name `providers:` gives its `kind`."""


def service_for(settings: ProviderSettings, *, transport: httpx.AsyncBaseTransport | None = None
                ) -> FalService | SpeechService:
    return PROVIDERS[settings.kind](settings, transport=transport)
