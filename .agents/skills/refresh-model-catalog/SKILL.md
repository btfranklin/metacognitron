---
name: refresh-model-catalog
description: Refresh Metacognitron's worker model catalog or correct one named model, provider route, or price.
---

# Refresh the Metacognitron model catalog

Use this skill for a catalog refresh or a request to research and update the supported models.
The catalog helps the harness select a worker that can complete a whole assignment.

## Correct one catalog entry

For a named model, route, or price correction, read the affected catalog and rate entries. Verify the exact model and field in the provider's current primary source. Change only affected entries and tests. Check the relationship between catalog limits, route prices, and the expense rate when the correction touches them. Use a targeted test or read-only metadata check. Reserve the full survey and suitability research for a catalog refresh.

## Verify the available models

- Start with the [current catalog](../../../src/metacognitron/swarm/model-catalog.yaml) and the
  [default settings](../../../src/metacognitron/swarm/settings.py). Check the effective local model
  and candidate IDs with `Settings.load()`. Print model IDs and key availability only.
- Use current official sources to find the best models in each provider's current
  generation. Include current general-purpose, high-capability, and efficient models
  when each has a useful role. Check the newest tier in each relevant model family.
  Use the public API ID even if the advertised name differs. Remove superseded worker
  choices. Prefer one concrete ID per model to aliases, batch variants, or duplicate modes.
- Check [OpenAI's model catalog](https://developers.openai.com/api/docs/models) and the
  [Gemini model catalog](https://ai.google.dev/gemini-api/docs/models) for the direct routes.
  Check [OpenRouter's models endpoint](https://openrouter.ai/api/v1/models) for strong
  current-generation models from other providers and for direct-model fallbacks.
  Include established frontier models and current strong open-weight candidates.
- Verify function calling, context and output limits, and current prices. Use read-only
  model metadata with the configured keys where possible. A successful metadata request
  confirms visibility. Treat a live tool call as a separate check. On OpenRouter, check
  the model's provider endpoints for tool support and at least one route within the
  configured price limits. A listing or usage ranking alone is insufficient.
- Check the provider's rate documentation and published price change dates. For
  OpenRouter, use endpoint prices to verify request price limits. The expense ledger
  uses the returned charge for routed calls. Record the source and review date.

## Research the assignments each model fits

- Look for firsthand reports from several independent users or communities for each
  exact model. Search beyond coding. Include research, synthesis, creative writing,
  revision, visual work, and bounded routine tasks where relevant. Prefer reports
  that give the task, model, settings, and result.
- Compare the reports with relevant public results. For creative work, consult
  [Arena's human creative-writing preferences](https://arena.ai/leaderboard/chat/text/creative-writing)
  and firsthand reports on prose, voice, or dialogue. For engineering, use reports
  about actual implementations, reviews, tool use, or verification. Provider model
  cards, public benchmarks, and local runs can support the conclusion.
- Check whether reports used different harnesses, reasoning settings, or provider
  endpoints. Note disagreements and thin evidence. Treat one result as one result.
  Keep findings from a narrow local task within that task's scope.
- Write a short `use_when` description in assignment terms. Give examples of the work
  and include a qualification that matters to the choice. Keep `evidence` links and
  `reviewed_on` beside it. Keep sources and prices out of the selector's suitability
  prompt. The harness applies cost after the selector returns suitable models.

## Apply and verify the refresh

- Update the catalog and [rate table](../../../src/metacognitron/core/rates.json) together.
  The catalog defines the default candidates. Set `context_tokens` and `search_routes` for
  each profile. Verify hosted search on each listed route. Use an empty list if no route
  supports it. Check the lead model in settings. Update tracked example settings
  and affected tests. Preserve direct-key preference and stable model IDs for
  existing workers. Retain a retired rate when existing records, checkpoints, or
  ledger recovery still need it.
- Update the [Orbit palette](../../../web/src/agent-appearance.ts) when the model list changes.
  Keep one hue per model family across direct and OpenRouter routes. Give each
  model a distinct shade. Use lighter shades for the higher tiers. Check that
  each current catalog ID has a color and that selection preserves it.
- Check local overrides for retired IDs. Update stale sample or project-default
  values when the refresh calls for it. Preserve intentional overrides and
  credentials. Keep local configuration, run data, and expense records out of Git.
- Run `pdm run check` and `npm --prefix web run check` from the repository root.
  Verify that the packaged catalog, default candidates, context limits, prices, and
  provider routes agree. Use mock transports for behavior checks. Use paid
  generation only for a live test within the user's requested scope.
- Report the enabled models and lead, added or retired entries, significant
  assignment recommendations, and any differences between catalog visibility and
  verified execution.
