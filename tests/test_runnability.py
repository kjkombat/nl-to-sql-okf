"""Offline tests: the agent builds, and the catalog calls are shaped correctly."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("GOOGLE_CLOUD_PROJECT", "test-project")
os.environ.setdefault("KC_LOCATION", "us-central1")
os.environ.setdefault("KC_ENTRY_GROUP", "acme_retail_okf")

from google.adk.agents import Agent  # noqa: E402
from google.adk.apps import App  # noqa: E402
from google.adk.models import LlmRequest  # noqa: E402

from app import catalog  # noqa: E402


def test_agent_runnability() -> None:
    import app.agent

    assert isinstance(app.agent.root_agent, Agent)
    assert app.agent.root_agent.name == "root_agent"
    assert isinstance(app.agent.app, App)
    assert app.agent.root_agent.before_model_callback is app.agent.add_catalog_context


def test_search_is_semantic_and_scoped_to_the_entry_group() -> None:
    client = MagicMock()
    client.search_entries.return_value = [
        SimpleNamespace(dataplex_entry=SimpleNamespace(name=f"e{i}")) for i in range(10)
    ]
    with patch.object(catalog, "_client", return_value=client):
        names = catalog.search_entries("total revenue 2026")

    request = client.search_entries.call_args.kwargs["request"]
    assert request.semantic_search is True
    assert request.name == "projects/test-project/locations/global"
    assert request.query.startswith("total revenue 2026 ")
    assert "entryGroups/acme_retail_okf/entries" in request.query
    assert names == [f"e{i}" for i in range(6)]


def test_lookup_context_returns_yaml_for_at_most_ten_entries() -> None:
    client = MagicMock()
    client.lookup_context.return_value = SimpleNamespace(context="resources: []")
    with patch.object(catalog, "_client", return_value=client):
        text = catalog.lookup_context([f"e{i}" for i in range(12)], "q")

    request = client.lookup_context.call_args.kwargs["request"]
    assert text == "resources: []"
    assert request.name == "projects/test-project/locations/us-central1"
    assert len(request.resources) == 10
    assert request.options["format"] == "yaml"


def test_callback_adds_context_to_the_request_only() -> None:
    import app.agent

    user_event = SimpleNamespace(
        author="user", content=SimpleNamespace(parts=[SimpleNamespace(text="revenue?")])
    )
    callback_context = SimpleNamespace(
        session=SimpleNamespace(events=[user_event]),
        user_content=SimpleNamespace(parts=[SimpleNamespace(text="and by channel?")]),
        state={},
    )
    request = LlmRequest()
    with patch.object(app.agent, "catalog_context", return_value="CTX") as fetch:
        app.agent.add_catalog_context(callback_context, request)

    fetch.assert_called_once_with("revenue? and by channel?")
    assert "KNOWLEDGE CATALOG CONTEXT:\nCTX" in request.config.system_instruction
    assert callback_context.state == {}
