"""What ran, for the roles `observability.feedback.readers` names: `GET /runs` lists the runs of their workspace, the
newest first, `GET /runs/{run_id}` has one with its steps, and `GET /runs/totals` says what they came to for each agent
and day. Nobody is told who asked, and of a private chat there is no text."""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import Depends, FastAPI
from pydantic import AwareDatetime

from keystone.core.answers import AnswerRecord
from keystone.core.principal import Principal
from keystone.core.results import utcnow
from keystone.observability.answers import Answers
from keystone.server.capabilities import FEEDBACK_REVIEW, requires
from keystone.server.paging import Paged

if TYPE_CHECKING:
    from keystone.agents import Keystone

Reader = Annotated[Principal, Depends(requires(FEEDBACK_REVIEW))]
Outcome = Literal["ok", "failed", "cancelled"]
TOTALS_OF = timedelta(days=30)
"""The time totals are for where nobody says since when."""
TOLD = {"run_id", "agent", "question", "text", "outcome", "error", "flags", "sent_back", "tokens", "cost", "seconds",
        "trace_id", "created_at"}
WORDS: dict[str, Any] = {"question": "", "text": "", "flags": []}


def _shown(run: AnswerRecord) -> dict[str, Any]:
    """`private`: its chat was. A check's warning may quote the answer, so it is left out there too."""
    said = run.model_dump(mode="json", include=TOLD) | {"code": run.support, "private": run.incognito}
    return said | WORDS if run.incognito else said


def run_history_routes(app: FastAPI, keystone: Keystone) -> None:
    def book() -> Answers:
        answers: Answers = keystone.services["observability"].answers
        return answers

    @app.get("/runs")
    async def runs(reader: Reader, page: Paged, agent: str | None = None, outcome: Outcome | None = None,
                   since: AwareDatetime | None = None, until: AwareDatetime | None = None) -> dict[str, Any]:
        """`since` and `until` need their time zone; a run at `until` is not among them."""
        found, more = await page.of(
            partial(book().runs, reader, agent=agent, outcome=outcome, since=since, until=until),
            lambda a: (a.created_at, a.run_id))
        return {"runs": [_shown(run) for run in found], "next": more}

    @app.get("/runs/totals")
    async def totals(reader: Reader, agent: str | None = None, since: AwareDatetime | None = None,
                     until: AwareDatetime | None = None) -> dict[str, Any]:
        """Days are in UTC. Without `since`: those of the 30 days before `until`, or before now."""
        begins = since or (until or utcnow()) - TOTALS_OF
        found = await book().totals(reader, agent=agent, since=begins, until=until)
        return {"since": begins, "until": until, "totals": [t.model_dump(mode="json") for t in found]}

    @app.get("/runs/{run_id}")
    async def one(run_id: str, reader: Reader) -> dict[str, Any]:
        run = await book().run(reader, run_id)
        return _shown(run) | {"steps": run.steps}
