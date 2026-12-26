# Handover, 26 December 2026

Where the work stands, what was just changed, and what to do next. Delete this file once it is worked off.

## The three repositories

| Repository | What it is |
|---|---|
| `keystone-agents` | The library, in five packages. Everything general belongs here |
| `keystone-frontend` | The page. It asks the server what it can do and shows only that |
| `keystone-travel-demo` | The example: prompts, settings and an MCP server, nothing else. Its `TUTORIAL.md` builds a project step by step |

To work on the library: see *Contributing* in the README. Lint, types, import rules and tests: `ruff check .`, `mypy`, `lint-imports`, `pytest`.
After a change to a setting, run `keystone settings` and put its output under the introduction of `documentation/configuration-reference.md`.

## Changed on this day

- **Only a clear yes is a yes.** The first word of an answer decided: "ok wait, wrong person" was taken as consent. Now only the option itself counts, or a word for yes that stands alone. Anything else goes to the agent as a new message.
- **Limits fit the model.** The room for a reply and the largest result shown whole were fixed numbers that didn't fit a window of 32,768 tokens. They are shares of the window now, and each model may have a `context:` of its own ([Limits that fit the model](documentation/models.md#limits-that-fit-the-model)). `read_back` follows the same limit; before, it had one of its own.
- **A table must be a table.** A malformed one was drawn with its headings as rows. It is sent back now, and one that was written twice is shown once.
- **Nothing is cut from an answer by guessing.** A pattern deleted a first sentence that looked like a remark on a correction, and could delete a real one. A corrected answer is now written between tags.
- **A member's failure is in the log** with where it happened.
- `keystone computer build` takes no `-p`: the tutorial was wrong.

The tutorial's way was tested from an empty folder with a small supply chain project: install, team, page, assistant, jobs, a bot, the helper's browser, and an MCP server by its address. Not tested: speech with Qwen3-TTS, and a real microphone.

## Measured, and not done

**Making the model call a tool each time** (`tool_choice: required`), so that the server holds every answer to its schema. The server does enforce the schema then, and not with `auto`. But `qwen3.8-flash-next` worked much worse: of three runs each on one question, all three were right when it was free, and none that finished was when it was made to. The small internal forms (`models/forms.py`) name their tool and are enforced. A tool without arguments needs a closed schema (`strict`) in that mode, or it is given made-up ones.

## First: repeat this on vLLM itself

All of the above was measured through a gateway in front of the model, not on vLLM directly. The gateway may be the cause of what went wrong, so test these again before deciding anything:

- **`tool_choice: required`**: is it still worse, or was it the gateway? If it is as good as `auto`, make it the way answers are handed in. Start vLLM with `--enable-auto-tool-choice` and the tool and reasoning parsers of the model.
- **`response_format` with a JSON schema** came back empty here.
- **The window**: vLLM reports `max_model_len`, so the warning "how much … reads at once is not known" should be gone without `context_tokens`.
- **Counting tokens**: `POST /tokenize` should be there, so prompts are counted exactly and not estimated from characters.
- **Speed**: one question to a lead with six helpers took 45 to 125 seconds here.

A question to test with, whose answer is known: the supply chain example (six suppliers with one message each; four orders are late, and stock covers two of them). Ask it at least five times each way, and compare the answers and not only the time.

## Next: patches to replace with general solutions

Found by reading the code on this day. Most have one root: **meaning is guessed from words, where a field should say it.** In this order:

1. **Unknown counts as complete.** `core/holding.py` guesses from four field names whether a list is whole. A cut list with another name passes, and "the highest" over it is accepted. Let a tool declare its total, and keep *unknown* as a third state with a caveat.
2. **A given number loses its unit.** `verify/held.py`: after "top 7", an invented "fell 7%" passes. Keep value and unit together.
3. **Which button needs a yes** (`computer/asking.py`) is read from 16 English words. "Place bid" or "Jetzt kaufen" match nothing. Decide by what the step does (a form that is sent) and keep the words as an addition.
4. **Settings that pass `keystone check` and fail in use**, such as an unknown voice, a `voices` folder that isn't there, or a mistyped sandbox role. Give settings that name a model, agent, tool or path a type of their own, and let one walk over the config resolve them all.
5. **Signs of figures** (`core/wording.py`): lists of verbs decide when a minus is dropped. Idea, tried but not measured: a reference that asks for the size alone, `{c1.value.size}`, and no lists. Measure first how often a model uses it.
6. **Comparisons and counts in prose** (`verify/comparing.py`, `counting.py`, `shares.py`): long English word lists find statements that should have been claims. Better: each statement carries its claims as a field, and code checks those. This changes the answer's schema, so measure it with the evals.
7. **Text the page takes apart** (`keystone-frontend`: `lib/split.ts`, `lib/run.ts`, `parts/asking.tsx`, `parts/assistant.tsx`). It finds the warning about outside content, failed tools, caveats and who wrote a message by English phrases. The server knows all of this: send it as fields.
8. **Smaller ones:** the slide count read from the request (`artifacts/slides.py`), rules heard in a chat (`agents/hearing.py`), several parsers for days and times, about six sentence splitters, three unit tables, and characters per token (learn it from what the server reports).
9. **The demo's tutorial** installs `server,mcp,artifacts,web`. Its later steps also need `files` (PDF in the handbook), `storage` (Postgres) and `connectors` (mail): name each at its step.

Fine as they are: retries and back-off, escaping and secret patterns, currency and calendar data, tracing, budgets and approvals.

Rule for all of them: no longer list of words and no branch for one case. Change the structure so that the case can't occur, and measure with real answers before and after.
