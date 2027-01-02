# Changes

## 0.1.0 (not released yet)

The first version. What it can do: [README](README.md). How to use it: [documentation](documentation/README.md).

- A reference in brackets of its own that names nothing held reads `(reference missing)` in an answer, not `([unresolved: w9.url])`; the answer is flagged as before. `contains` in a test case finds words in a table of the answer too.
- `make_media` makes pictures, video, voice, music and sound with fal or an OpenAI-compatible speech server (`media:`). Nothing is sent before a yes, each time, with the whole prompt and fal's price estimate; a job is sent once and never again by itself; results are checked by their address, redirects, size and first bytes. Without a kind that can be made the tool is not given, and nothing complains.
- `save_text` and `change_text` write typed figures where the agent's `figures` check is `log` or `off`; such a file is marked as typed and not confirmed, keeps the mark, and is no source for a figure. `folder.texts` adds endings such as `.html`, `.sql` or `.py`; `open_file` reads them as they stand, and braces in code are kept unless they name a held result.
- Code in an answer stays letter for letter: braces in a block of code or between backticks are left alone unless they name a held result, and tags stay in a block. An address nobody gave is still taken out of it, unless it leads to nobody (`http://localhost:3000`). A figure typed in a block is refused where `figures` is `send_back`; where it is `log`, the reader isn't told of it. A doubt under an answer stands in one line and quotes only the sentences it is about, three at most.
- Team skills: `/skills/shared` keeps skills for the whole team, given to each agent that names one in `skills:` from its next question on, on every server that shares the database (migration 0031). A person's own skill of the same name wins for that person. `GET /agents/specs` carries each agent's `labels`.
- `GET /agents/parts` tells an editor what an agent written over HTTP may name: models, tools, MCP servers with their tools, skills, collections and members.
- `server.serve_saved` serves agents made over HTTP from the moment they are saved, without a restart. It is off by default.
- `POST /agents/specs/try` has a draft answer one question before it is saved. What it would change or send is listed and not done, and nothing is kept.
- An agent can have the tools of several MCP servers: `mcp:` takes one or a list. In a list each tool is called `<server>__<tool>`, so equal names are told apart and stay the same whichever server answers; an agent with one server is as before. `approval:` and a person's rules against a tool hold under both names, and a server that is away is named to the agent, which goes on with the others.
- MCP servers can be added, tested, changed and removed while the app runs (`/mcp/servers`), by the roles in `server.mcp_editors`; by default there are none. Their headers are sealed, and a tool reaches no agent before somebody accepted it.
- `keystone.evals.Drafted` runs test cases against a draft or an earlier version of an agent while the app runs. What it would change is noted and not done, files in the person's folder and messages to their other agents included. `Keystone.before_save` lets the project refuse a new version, for instance until its tests pass.
- Pages a model opens and what an agent's computer connects to never reach the addresses where clouds hand out a machine's keys, whatever `allow_networks` says.
- `GET /runs`, `GET /runs/{run_id}` and `GET /runs/totals` show what ran in a workspace, with its steps, and what it came to for each agent and day. They are for the roles in `observability.feedback.readers`, who could read only answers found wrong until now; look at whom you gave that role.
- A model's `requests_per_minute` caps the calls a minute to its server and key, shared by every model and effort on them; each keystone process counts on its own.
