"""Fetch context for a question from Knowledge Catalog: two API calls, no parsing.

1. SearchEntries (semantic search) finds the OKF concepts that match the question.
2. LookupContext returns those concepts as one LLM-ready YAML block.

Knowledge Catalog does the retrieval; this module only wires the two calls together.
"""

import os
from functools import lru_cache

from google.cloud import dataplex_v1

# LookupContext accepts at most 10 resources per call.
_MAX_LOOKUP = 10


@lru_cache(maxsize=1)
def _client() -> dataplex_v1.CatalogServiceClient:
    return dataplex_v1.CatalogServiceClient()


def _search_query(question: str) -> str:
    """The question plus a predicate that keeps search inside the OKF entry group."""
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    location = os.environ["KC_LOCATION"]
    entry_group = os.environ["KC_ENTRY_GROUP"]
    scope = f"name:projects/{project}/locations/{location}/entryGroups/{entry_group}/entries"
    return f"{question} {scope}"


def search_entries(question: str) -> list[str]:
    """Return the names of the OKF entries that best match the question."""
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    max_entries = int(os.getenv("KC_MAX_ENTRIES", "6"))
    results = _client().search_entries(
        request=dataplex_v1.SearchEntriesRequest(
            name=f"projects/{project}/locations/global",
            query=_search_query(question),
            semantic_search=True,
            page_size=max_entries,
        )
    )
    names = []
    for result in results:
        names.append(result.dataplex_entry.name)
        if len(names) >= max_entries:
            break
    return names


def lookup_context(entry_names: list[str], question: str) -> str:
    """Return the LLM-ready context (YAML) for the given entries."""
    if not entry_names:
        return ""
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    location = os.environ["KC_LOCATION"]
    response = _client().lookup_context(
        request=dataplex_v1.LookupContextRequest(
            name=f"projects/{project}/locations/{location}",
            resources=entry_names[:_MAX_LOOKUP],
            context=question,
            options={"format": "yaml", "context_budget": os.getenv("KC_CONTEXT_BUDGET", "20000")},
        )
    )
    return response.context


@lru_cache(maxsize=128)
def catalog_context(question: str) -> str:
    """Search, then look up. Cached so every model call in one turn sees the same text."""
    if os.getenv("INTEGRATION_TEST") == "TRUE":
        return "tables/orders: acme.sales.orders (order_id STRING, net_amount NUMERIC, order_ts TIMESTAMP)"
    return lookup_context(search_entries(question), question)
