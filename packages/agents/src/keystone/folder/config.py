"""The `folder:` section of keystone.yaml."""

from __future__ import annotations

import re

from pydantic import Field, field_validator

from keystone.core.strict import Strict
from keystone.documents.config import ReadLimits

TEXT_ENDING = re.compile(r"\.[a-z0-9]{1,10}")
NOT_TEXT = frozenset({
    ".csv", ".tsv", ".desktop",  # data, which is written by `save_data`, and files a desktop would start
    ".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xlsm", ".xls", ".xlsb", ".ods", ".odt", ".odp",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".tif", ".tiff", ".heic",
    ".zip", ".gz", ".tar", ".7z", ".rar", ".exe", ".dll", ".so", ".bin", ".dat", ".pkl", ".parquet", ".db", ".sqlite",
    ".mp3", ".mp4", ".wav", ".ogg", ".webm", ".mov", ".avi", ".woff", ".woff2", ".ttf", ".otf", ".class", ".jar",
    ".wasm", ".pyc"})
"""Endings of files that are not text, or are data: they are never written as text."""


class FolderConfig(Strict):
    dir: str = Field(default="var/folders", description="where the folders are kept, relative to the project")
    max_bytes: int = Field(default=25_000_000, gt=0, description="size of one file")
    max_files: int = Field(default=500, ge=1, description="files one person may have")
    max_total_bytes: int = Field(default=500_000_000, gt=0, description="size of all files of one person")
    show_chars: int = Field(default=12_000, gt=0, description="text of a file an agent sees at once; the rest is held")
    read: ReadLimits = Field(default_factory=ReadLimits, description="what reading one file may cost")
    texts: list[str] = Field(default=[".md", ".txt"], description=(
        "endings of the texts `save_text` may write, such as .md, .html or .sql; they are read as they stand. Never "
        ".csv or a binary file"))

    @field_validator("texts")
    @classmethod
    def _texts_are_text(cls, texts: list[str]) -> list[str]:
        for ending in texts:
            if not TEXT_ENDING.fullmatch(ending):
                raise ValueError(f"'{ending}' is not an ending: write it with a dot, such as .html")
            if ending in NOT_TEXT:
                raise ValueError(f"{ending} is not a text: data is written by save_data, and binary files are not "
                                 "written here at all")
        if not texts:
            raise ValueError("there must be at least one ending of a text, such as .md")
        return texts
