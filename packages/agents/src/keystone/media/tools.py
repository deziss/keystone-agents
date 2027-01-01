"""`make_media`: a picture, video, voice, music or sound made by a provider the project names, after a yes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from langchain_core.tools import BaseTool
from pydantic import Field

from keystone.core.run import current
from keystone.core.tooling import Runtime, call_key, own_tool

if TYPE_CHECKING:
    from keystone.media.book import Media


def media_tool(media: Media) -> BaseTool:
    async def make_media(
            kind: Annotated[str, Field(description="picture, video, voice, music or sound")],
            prompt: Annotated[str, Field(description=(
                "what is to be shown, said, sung or played. For a voice and a sound, the words or the sound's "
                "description go here too"))],
            title: Annotated[str, Field(description="a short name for the file, in two to five words")],
            runtime: Runtime,
            shape: Annotated[str | None, Field(description="a picture's or a video's shape: 1:1, 16:9, 9:16 …")] = None,
            size: Annotated[str | None, Field(description="1K, 2K or 4K (picture); 720p, 1080p or 4k (video)")] = None,
            seconds: Annotated[int | None, Field(description="the length of a video, music or sound, in seconds")]
            = None,
            voice: Annotated[str | None, Field(description="the voice of a voice, by name")] = None,
            language: Annotated[str | None, Field(description="the language of a voice, such as en-US")] = None,
            from_picture: Annotated[str | None, Field(description="a picture made in this chat, to start from")] = None,
            revises: Annotated[str | None, Field(description="a file made in this chat, to make anew instead")] = None,
    ) -> tuple[str, dict[str, Any]]:
        """Make a picture, video, voice, music or sound with a provider. The person sees what is sent, the service, the
        model, the length or size, the price estimate and the whole prompt, and says yes or no each time: a file is made
        only after a yes. What is made is kept in the chat beside the answer. The answer says what was made; it never
        says that you have seen or heard it."""
        from keystone.media.book import Request

        ctx = current(runtime)
        request = Request(kind=kind, prompt=prompt, title=title, shape=shape, size=size, seconds=seconds,
                          voice=voice, language=language, from_picture=from_picture, revises=revises)
        return await media.make(ctx, call_key(runtime), request)

    return own_tool(make_media, holds=True, needs_person=True, does="makes")
