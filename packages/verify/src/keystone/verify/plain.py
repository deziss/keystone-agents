"""An agent that ends by writing its answer as text, as LangChain's own agents do (`answer: text`, `report: text`).
Its references are filled in and its checks run as with a submitted answer: what they refuse goes back as a message."""

from __future__ import annotations

import re
from typing import Any

from langchain.agents.middleware import hook_config
from langchain_core.messages import AIMessage, HumanMessage

from keystone.core.run import current
from keystone.core.state import DRAFT, FINAL, REMINDER_NAME
from keystone.verify.middleware import SubmitMiddleware, SubmitState, is_last
from keystone.verify.schemas import Answer, Report

NOTHING = "Your last message has no text, so nobody can read an answer. Write the whole {target} as text."
REFUSED = "Not accepted yet. The reader sees neither this message nor what you wrote before"
"""How such a message opens. A model now and then copies it into its next answer: from there on nothing is meant for a
reader."""
AGAIN = (REFUSED + ": write the whole {target} again between <{target}> and </{target}>. Only what stands between them "
         "is shown to the reader. Put this right:\n{problems}")


def between(text: str, target: str) -> str:
    """What was written again, without what was said around it to whoever sent it back."""
    found = re.search(rf"<{target}>(.*?)(?:</{target}>|\Z)", text, re.DOTALL)
    return found[1].strip() if found and found[1].strip() else text


class PlainText(SubmitMiddleware):
    """Takes the agent's last words as its answer or report."""

    def __init__(self, target: Any, **settings: Any) -> None:
        super().__init__(target, Answer, **settings)
        self.tools, self.hands_in = [], None

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state: SubmitState, runtime: Any) -> dict[str, Any] | None:
        last = state["messages"][-1] if state["messages"] else None
        if not isinstance(last, AIMessage) or last.tool_calls or state.get(FINAL):
            return None
        ctx, asked = current(runtime), int(state.get("keystone_nudges") or 0)
        text = str(last.text).partition(REFUSED)[0].strip()
        if not text.strip():
            if asked < self.reminders and not is_last(state):
                return {"messages": [HumanMessage(NOTHING.format(target=self.target), name=REMINDER_NAME)],
                        "keystone_nudges": asked + 1, "jump_to": "model"}
            text = (state.get(DRAFT) or {}).get("summary", "")
        elif state.get(DRAFT):
            text = between(text, self.target)
        judged = await self._judged(Answer(summary=text), state, ctx)
        if judged.sent_back:
            refused = judged.verdict.refused
            ctx.emit("answer.sent_back", target=self.target, attempt=judged.attempt, problems=len(refused))
            again = "\n".join([AGAIN.format(target=self.target, problems="\n".join(f"- {i.message}" for i in refused)),
                               *self._heard(ctx)])
            return {**self._sent_back(refused, judged.attempt, state, ctx, judged.graded),
                    DRAFT: {"summary": text}, "messages": [HumanMessage(again, name=REMINDER_NAME)], "jump_to": "model"}
        ended = self._ended(judged, ctx)
        if self.target == "report":
            ended[FINAL]["object"] = Report(findings=[ended[FINAL]["object"]["summary"]]).model_dump()
        return ended
