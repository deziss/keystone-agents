"""The `media:` section of keystone.yaml: which providers are used, with which key, and which model makes each kind of
media. A provider without its key (or address) offers nothing; a kind whose provider is missing is refused here."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from keystone.core.settings import Secret
from keystone.core.strict import Strict
from keystone.media.kinds import KINDS


class ProviderSettings(Strict):
    kind: Literal["fal", "openai"] = Field(description="fal's queue, or an OpenAI-compatible speech server")
    api_key: Secret | None = Field(default=None, description="its key; an empty one is no key")
    base_url: str | None = Field(default=None, description="an OpenAI-compatible server's address, such as http://speech:8000/v1")
    hosts: list[str] = Field(default=["fal.media"], description=(
        "where a provider's results may be fetched from: these hosts and their subdomains, and only over https"))


class KindSettings(Strict):
    provider: str = Field(description="a provider of `media.providers`")
    model: str = Field(description="the model's endpoint id, as the provider names it")
    edit_model: str | None = Field(default=None, description="a picture made from a picture")
    image_model: str | None = Field(default=None, description="a video made from a picture")
    voice: str | None = Field(default=None, description="the voice of a voice, when the person names none")
    fields: dict[str, str] = Field(default_factory=dict, description=(
        "this model's name for one of ours: `{prompt: text}`; for a model that names things otherwise"))


class MediaConfig(Strict):
    providers: dict[str, ProviderSettings] = Field(default_factory=dict, description="services, by name")
    kinds: dict[str, KindSettings] = Field(default_factory=dict, description=(
        f"what makes each kind: {', '.join(KINDS)}"))
    max_bytes: int = Field(default=200_000_000, gt=0, description="size of one result; a larger one is refused")
    wait_seconds: int = Field(default=900, ge=10, le=3600, description="how long a job is waited for, then left")

    @model_validator(mode="after")
    def _known(self) -> MediaConfig:
        for kind, settings in self.kinds.items():
            if kind not in KINDS:
                raise ValueError(f"'{kind}' is not a kind of media: there are {', '.join(KINDS)}")
            if settings.provider not in self.providers:
                raise ValueError(f"{kind} names the provider '{settings.provider}', which `providers:` does not have")
        return self
