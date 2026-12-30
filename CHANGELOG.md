# Changes

## 0.1.0 (not released yet)

The first version. What it can do: [README](README.md). How to use it: [documentation](documentation/README.md).

- `GET /agents/parts` tells an editor what an agent written over HTTP may name: models, tools, MCP servers with their tools, skills, collections and members.
- `server.serve_saved` serves agents made over HTTP from the moment they are saved, without a restart. It is off by default.
- `POST /agents/specs/try` has a draft answer one question before it is saved. What it would change or send is listed and not done, and nothing is kept.
