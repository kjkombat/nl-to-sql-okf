# NL-to-SQL Agent — OKF + Knowledge Catalog

A starter NL-to-SQL agent for warehouses **outside BigQuery** (Snowflake, Postgres, Oracle, …). It
uses an [Open Knowledge Format (OKF)](https://github.com/GoogleCloudPlatform/open-knowledge-format)
bundle as the store of everything the model needs to know about your schema: tables, columns,
metrics, certified SQL and business rules. The bundle is published to
[Knowledge Catalog](https://docs.cloud.google.com/knowledge-catalog/docs/retrieve-data-context) with
`kcmd`, Google's Metadata-as-Code CLI. At runtime the agent asks Knowledge Catalog for the few
concepts relevant to each question and writes SQL from them. There is no retrieval code, no markdown
parsing and no context stuffing.

> BigQuery tables are catalogued automatically, so they need no bundle. This recipe is for the
> case where the schema lives somewhere Knowledge Catalog can't harvest on its own, and OKF is the
> bridge.

## Agent Details
| Attribute | Detail |
| :-- | :-- |
| Interaction Type | Conversational |
| Complexity | Beginner |
| Agent Type | Single Agent |
| Components | Callbacks, Knowledge Catalog (SearchEntries + LookupContext), OKF, kcmd |

## How it works

```mermaid
flowchart LR
  B["OKF bundle<br/>(markdown + YAML)"] -->|"kcmd push<br/>(one-time / CI)"| KC[("Knowledge Catalog<br/>entry group")]
  Q["User question"] --> CB["before_model_callback"]
  CB -->|"1. SearchEntries<br/>semantic_search=True"| KC
  KC -->|"top-k concept names"| CB
  CB -->|"2. LookupContext"| KC
  KC -->|"LLM-ready YAML"| CB
  CB -->|"context added to this<br/>model call only"| G["Gemini writes SQL"]
```

- `okf/acme_retail/`: the sample bundle (the Acme Retail bundle from the OKF project). It has a
  table, metrics, certified SQL ("attested computations") and finance policies.
- `app/catalog.py`: the two Knowledge Catalog calls. `search_entries()` runs a semantic search
  limited to the bundle's entry group; `lookup_context()` turns the hits into one YAML block.
- `app/agent.py`: one ADK `Agent`. Its `before_model_callback` fetches the context for the
  question and appends it to the outgoing request with `llm_request.append_instructions`.
- `Makefile`: `make kcmd`, `make okf-setup` and `make okf-push` build `kcmd` and publish the bundle.

### Why the agent isn't overloaded with context

- **Only what's relevant.** Each turn sends the model the handful of concepts semantic search
  picked (`KC_MAX_ENTRIES`, default 6), sized to `KC_CONTEXT_BUDGET`. The bundle can grow to
  thousands of concepts without the prompt growing with it.
- **Nothing lands in the session.** The context is added to the model request in the callback,
  not to session state or events. The session holds only questions and answers, so context is
  never replayed on later turns and session events stay small. Exposing the two calls as tools
  would store every lookup result in the session.
- **Fresh per turn.** Each turn searches with the conversation's user messages, so a follow-up
  like *"and by channel?"* keeps its topic. Both calls together typically take a few hundred
  milliseconds, which is cheaper than carrying large context through every later turn.
- **Governed.** Entries inherit IAM from the entry group, so the agent only sees what its identity
  may read.

## Generate an OKF bundle for your schema

OKF is plain markdown with YAML front matter, one file per concept (see the
[spec](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/main/SPEC.md)). You can
produce it any way you like:

- **Let an agent write it.** The OKF repo ships a
  [reference agent](https://github.com/GoogleCloudPlatform/open-knowledge-format#how-the-reference-agent-works)
  that walks a source's metadata and writes one OKF doc per table and concept. It can then crawl
  documentation URLs you seed, to enrich those docs or add reference pages.

  ```bash
  git clone https://github.com/GoogleCloudPlatform/open-knowledge-format && cd open-knowledge-format
  python3.13 -m venv .venv && .venv/bin/pip install -e .[dev]
  .venv/bin/python -m reference_agent enrich --source bq --dataset <project>.<dataset> \
      --web-seed-file seeds.txt --out ./bundles/<name>
  ```

  Today its built-in source is BigQuery (`--source bq`). For other warehouses, add a source next to
  `src/reference_agent/sources/bigquery.py`, or generate the files from your warehouse's
  `INFORMATION_SCHEMA` or your existing catalog export (Atlan, Collibra, Unity Catalog).
- **Write or curate it by hand.** Metrics, certified SQL and policies are often best written by the
  people who own them. Put the bundle in git and review it like code.
- **Browse it.** The OKF repo includes a graph viewer; `okf/acme_retail/viz.html` is the generated
  view of the sample bundle.

> [!WARNING]
> **Clean third-party OKF exports before uploading to Knowledge Catalog (Dataplex).**
> Automated OKF exports from external catalog providers such as **Atlan** frequently include large
> volumes of irrelevant or non-runnable content—for example, verbatim BI / Power BI DAX measures,
> UI formatting placeholders, duplicate YAML metadata headers, and unverified or deprecated metrics.
> Always strip non-runnable BI formulas, redundant metadata, and stale definitions from your OKF
> bundle **before** running `kcmd push`. Uploading raw exports wastes `LookupContext` token budget,
> dilutes model attention across competing definitions, inflates thinking-token latency, and causes
> the model to hallucinate BI display names instead of warehouse SQL columns.

## Caching, thinking & scaling to production

`app/agent.py` includes four lightweight, warehouse-agnostic patterns for Vertex AI Gemini:

- **Multi-region session affinity (`X-Vertex-AI-Session-Id`).** Because `GOOGLE_CLOUD_LOCATION`
  defaults to `global`, `add_catalog_context` attaches an `X-Vertex-AI-Session-Id` header keyed by a
  hash of the static prefix (`system_instruction`). Consistent-hash routing directs requests sharing
  the same retrieved catalog subset to the same serving replica, enabling high implicit prefix-cache
  hit rates even on Turn 1 of a new session.
- **Prefix-first dynamic date suffix (`AS_OF_DATE`).** Today's UTC date (or a fixed `AS_OF_DATE` for
  evals) is appended to `llm_request.contents` as a trailing dynamic suffix rather than inside
  `system_instruction`. Keeping timestamps out of the static prefix preserves byte-0 prefix
  invariance so implicit caches stay warm across days and eval runs.
- **Cache telemetry (`log_cache_usage`).** An `after_model_callback` logs `prompt_token_count` and
  `cached_content_token_count` (`hit %`) so you can verify cache hits in logs.
- **Gemini 3.x & 4.x thinking controls (`MODEL_THINKING_LEVEL`, `MODEL_INCLUDE_THOUGHTS`).**
  `build_generate_content_config()` applies `ThinkingConfig(thinking_level=..., include_thoughts=...)`
  for both `gemini-3*` and `gemini-4*` models. Note that **Gemini 4 series models require
  `thinking_level` (they reject `thinking_budget`) and rely on implicit/durable prefix caching rather
  than explicit `CachedContent` APIs**.

### Scaling beyond SQL generation

This starter repo intentionally stops at SQL generation (no execution tool). If you later attach a
live warehouse execution tool (e.g., via MCP), consider adding:

1. **Two-stage split (Investigator → Synthesizer):** Keep SQL reasoning on a strong
   investigator model and hand raw rows to a fast, history-free synthesizer (e.g., `Flash-Lite` with
   thinking off) for user-facing formatting.
2. **Pre-execution SQL gate & multi-turn filter ledger:** Validate generated SQL with `sqlglot` in
   `before_tool_callback` (read-only enforcement, syntax/dialect checks, and multi-turn `WHERE`
   filter preservation) before hitting the warehouse.
3. **Read-only SQL result cache & async fleet telemetry:** Add a short-TTL in-memory cache for
   identical read-only queries, and wire ADK's `BigQueryAgentAnalyticsPlugin` with a
   `content_formatter` that scrubs catalog prefixes and raw query rows before writing.

## Setup

1. **Python environment** (this directory has its own `.venv`):

   ```bash
   uv venv .venv && source .venv/bin/activate && uv pip install -r requirements.txt
   # or, without uv:
   python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
   ```

   `make install` does the uv version.
2. **Configure.** `cp .env.example .env`, then set `GOOGLE_CLOUD_PROJECT`, `KC_LOCATION` (a Dataplex
   region, e.g. `us-central1`), `KC_ENTRY_GROUP` and `SQL_DIALECT` (the dialect of the warehouse your
   bundle describes).
3. **Authenticate** and enable the API:

   ```bash
   gcloud auth login && gcloud auth application-default login
   gcloud services enable dataplex.googleapis.com aiplatform.googleapis.com --project <project>
   ```

   Roles: `roles/dataplex.catalogViewer` to run the agent. To publish you also need
   `roles/dataplex.entryGroupOwner`, `roles/dataplex.entryTypeOwner` and
   `roles/dataplex.aspectTypeOwner`.
4. **Publish the bundle with kcmd** (needs git, Node.js/npm and [Bun](https://bun.sh)):

   ```bash
   make kcmd        # clones GoogleCloudPlatform/knowledge-catalog into .kcmd/ and builds kcmd
   make okf-setup   # one-time: entry group, `okf-bundle` entry type, `okf` aspect type
   make okf-push    # one entry per OKF file; re-run after editing the bundle (idempotent)
   ```

   `kcmd` reads project and region from `gcloud config`; the Makefile sets them from `.env` for
   each run. To publish your own bundle: `make okf-push BUNDLE=/path/to/your/bundle`. Allow a few
   minutes for new entries to show up in semantic search. Background: [Scale OKF bundles across an
   organization with Knowledge Catalog](https://cloud.google.com/blog/products/data-analytics/scale-okf-bundles-across-an-organization-with-knowledge-catalog).

## Run

```bash
make playground
```

Select the `app` folder, then ask:

- *"What was recognized revenue for fiscal year 2026?"* (the context includes the certified
  revenue SQL, which the agent reuses)
- *"How many orders were cancelled per channel last month?"* (written from the `orders` table
  concept)
- *"What is gross margin by region?"* (the bundle has no region, so the agent should say so
  rather than invent a column)

The agent only generates SQL. Run it with your warehouse's own client or an MCP tool.

## Test

`make test` runs offline tests (the agent builds and the catalog requests are shaped correctly),
then an integration test that calls Gemini live with Knowledge Catalog stubbed
(`INTEGRATION_TEST=TRUE`). The integration test needs ADC and is skipped without it.

## Deploy

Use the ADK-native path, e.g. `adk deploy agent_engine` or `adk deploy cloud_run`, and pass the
same `.env` values. Grant the runtime identity `roles/dataplex.catalogViewer`, or search fails with
`dataplex.projects.search` denied. On Agent Runtime, each trace shows the `SearchEntries` and
`LookupContext` calls next to the model call, and the prompt shows the exact context the model
received.

## Good to know

- `LookupContext` returns each entry's description, labels and **overview** (the markdown body).
  It does **not** render custom aspects, so the `okf` aspect's structured fields (`verified`,
  `stale_after`, `sources`) reach the model only if the markdown body states them. Read the aspect
  with `entries.get` if you need it.
- `kcmd` also publishes `index.md` and `log.md` as entries, to keep the bundle's hierarchy. They can
  appear in search hits. To narrow search further, add predicates to the query in `app/catalog.py`,
  e.g. `aspect:<project>.<location>.okf.okf_type=Metric`.
- Knowledge Catalog search matches the text it's given; it doesn't rewrite multi-turn questions.
  For complex follow-ups, see the
  [Knowledge Catalog discovery agent](https://docs.cloud.google.com/knowledge-catalog/docs/use-discovery-agent),
  which reformulates queries before searching.

## Credits

The `okf/acme_retail` sample bundle is from
[GoogleCloudPlatform/knowledge-catalog](https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/main/okf/bundles/acme_retail)
(Apache 2.0). OKF is specified in
[GoogleCloudPlatform/open-knowledge-format](https://github.com/GoogleCloudPlatform/open-knowledge-format).
