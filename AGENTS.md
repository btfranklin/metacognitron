# Project guide

This project has two runtimes: the Python agent core and swarm service, and the TypeScript 3D interface.

- `src/metacognitron/` exposes the public Python API for agents and teams.
- `src/metacognitron/core/` owns context edits, requests, checkpoints, artifacts, and expenses. Keep it independent of the web service.
- `src/metacognitron/swarm/` owns coding tools, agent scheduling, shared state, and HTTP events.
- `web/` owns the Three.js scene and user controls. Render real server state.
- Before changing agent behavior, read [who controls working context](docs/context-ownership.md).
  Preserve the agent’s control over working notes and task strategy. Keep task-specific
  acceptance rules in the application or evaluator.
- Store authored model prompts in packaged Markdown files.
- Preserve user instructions, original results, and action outcomes outside editable context.
- Never replay an action whose recorded outcome is unknown. Let the user inspect it.
- Use PDM for Python and npm for the web application.
- Use `perfect-doc.toml` for Markdown. Run `pdm run docs` after documentation changes.
  The offline Perfect Doc check is part of `pdm run check`.
- Run `pdm run check` and `npm --prefix web run check` after changes.
- Use simple current data structures. Do not add compatibility paths or schema versions.
- In documentation, write for the reader and the task. Use plain, direct English.
  Prefer short sentences and familiar words, but keep precise technical terms when
  they help. Use the same term for the same thing. In procedures, warnings, and
  requirements, spell out negatives when that makes the instruction easier to scan.
- Never add eyebrow text.

