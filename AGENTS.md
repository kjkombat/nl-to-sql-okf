# NL-to-SQL Agent — OKF + Knowledge Catalog

## Intent

A clone-and-build NL-to-SQL agent for warehouses Knowledge Catalog can't harvest by itself. The
schema knowledge lives in an OKF bundle published to Knowledge Catalog with `kcmd`. The agent
fetches only the relevant concepts per question. The interesting part is the
`before_model_callback` in `app/agent.py` and the two calls in `app/catalog.py`.

## When To Use

- The warehouse isn't BigQuery, and you want grounded SQL generation without building retrieval.
- Schema, metric and policy knowledge is curated as OKF, or can be generated as OKF.
- Context must stay small and out of the session (long conversations, managed session stores).

## End-to-end flow

```
OKF bundle (git) -> kcmd setup/push -> Knowledge Catalog entry group
question -> before_model_callback -> SearchEntries (semantic) -> LookupContext -> request instructions -> Gemini -> SQL
```

## Files to study (in order)

1. `app/agent.py`: `add_catalog_context`, which puts the context on the request only.
2. `app/catalog.py`: `search_entries` (scoped with a `name:` predicate) and `lookup_context`.
3. `Makefile`: how `kcmd` is built and pointed at the bundle and `.env`.
