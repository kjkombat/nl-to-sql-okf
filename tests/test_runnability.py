"""Offline tests: the agent builds, callbacks enforce caching rules, and catalog calls are shaped right."""

import logging
import os
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("GOOGLE_CLOUD_PROJECT", "test-project")
os.environ.setdefault("KC_LOCATION", "us-central1")
os.environ.setdefault("KC_ENTRY_GROUP", "acme_retail_okf")

from google.adk.agents import Agent  # noqa: E402
from google.adk.apps import App  # noqa: E402
from google.adk.models import LlmRequest  # noqa: E402
from google.genai import types  # noqa: E402

from app import catalog  # noqa: E402


def test_agent_runnability() -> None:
    import app.agent

    assert isinstance(app.agent.root_agent, Agent)
    assert app.agent.root_agent.name == "root_agent"
    assert isinstance(app.agent.app, App)
    assert app.agent.root_agent.before_model_callback is app.agent.add_catalog_context
    assert app.agent.root_agent.after_model_callback is app.agent.log_cache_usage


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


def test_callback_adds_context_dynamic_date_and_session_affinity(monkeypatch) -> None:
    import app.agent

    monkeypatch.setenv("AS_OF_DATE", "2026-09-27")
    user_event = SimpleNamespace(
        author="user", content=SimpleNamespace(parts=[SimpleNamespace(text="revenue?")])
    )
    callback_context = SimpleNamespace(
        session=SimpleNamespace(id="sess-123", events=[user_event]),
        user_content=SimpleNamespace(parts=[SimpleNamespace(text="and by channel?")]),
        state={},
    )
    request = LlmRequest(
        model="gemini-4-hydrogen",
        config=types.GenerateContentConfig(
            http_options=types.HttpOptions(headers={"Accept": "application/json"})
        ),
    )
    with patch.object(app.agent, "catalog_context", return_value="CTX") as fetch:
        app.agent.add_catalog_context(callback_context, request)

    fetch.assert_called_once_with("revenue? and by channel?")
    assert "KNOWLEDGE CATALOG CONTEXT:\nCTX" in request.config.system_instruction
    assert "2026-09-27" not in request.config.system_instruction
    assert len(request.contents) == 1
    assert "TODAY'S DATE (UTC): 2026-09-27." in request.contents[0].parts[0].text
    assert request.config.http_options is not None
    assert request.config.http_options.headers["Accept"] == "application/json"
    assert request.config.http_options.headers["X-Vertex-AI-Session-Id"].startswith("okf-prefix-")
    assert callback_context.state == {}


def test_prefix_affinity_is_date_invariant_and_date_suffix_is_idempotent(monkeypatch) -> None:
    import app.agent

    ctx = SimpleNamespace(session=SimpleNamespace(id="s1", events=[]), user_content=None)
    req_a = LlmRequest(model="gemini-4-hydrogen")
    req_b = LlmRequest(model="gemini-4-hydrogen")

    with patch.object(app.agent, "catalog_context", return_value="SAME_CTX"):
        monkeypatch.setenv("AS_OF_DATE", "2026-09-27")
        app.agent.add_catalog_context(ctx, req_a)
        app.agent._append_dynamic_date_suffix(req_a)

        monkeypatch.setenv("AS_OF_DATE", "2026-11-22")
        app.agent.add_catalog_context(ctx, req_b)

    assert len(req_a.contents) == 1
    assert req_a.config.system_instruction == req_b.config.system_instruction
    assert (
        req_a.config.http_options.headers["X-Vertex-AI-Session-Id"]
        == req_b.config.http_options.headers["X-Vertex-AI-Session-Id"]
    )


def test_as_of_date_defaults_to_today_utc(monkeypatch) -> None:
    import app.agent

    monkeypatch.delenv("AS_OF_DATE", raising=False)
    today = datetime.now(UTC).date().isoformat()
    assert today in app.agent._as_of_date_text()


def test_build_generate_content_config_for_gemini_4() -> None:
    import app.agent

    cfg_low = app.agent.build_generate_content_config(
        "gemini-4-hydrogen", thinking_level="low", include_thoughts=False
    )
    assert cfg_low.thinking_config is not None
    assert cfg_low.thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert cfg_low.thinking_config.include_thoughts is False

    cfg_high = app.agent.build_generate_content_config(
        "gemini-4-hydrogen", thinking_level="high", include_thoughts=True
    )
    assert cfg_high.thinking_config is not None
    assert cfg_high.thinking_config.thinking_level == types.ThinkingLevel.HIGH
    assert cfg_high.thinking_config.include_thoughts is True

    cfg_default = app.agent.build_generate_content_config(
        "gemini-4-hydrogen", thinking_level="", include_thoughts=False
    )
    assert cfg_default.thinking_config is None

    cfg_other = app.agent.build_generate_content_config(
        "other-model", thinking_level="low", include_thoughts=False
    )
    assert cfg_other.thinking_config is None


def test_log_cache_usage_logs_hit_percentage_and_skips_partial(caplog) -> None:
    import app.agent

    ctx = SimpleNamespace(agent_name="root_agent")
    partial_resp = SimpleNamespace(
        partial=True,
        usage_metadata=SimpleNamespace(prompt_token_count=1000, cached_content_token_count=900),
    )
    final_resp = SimpleNamespace(
        partial=False,
        usage_metadata=SimpleNamespace(prompt_token_count=10000, cached_content_token_count=9500),
    )
    with caplog.at_level(logging.INFO, logger="app.agent"):
        app.agent.log_cache_usage(ctx, partial_resp)
        assert not caplog.records
        app.agent.log_cache_usage(ctx, final_resp)
        assert len(caplog.records) == 1
        assert "prompt=10000 cached=9500 (95.0%)" in caplog.records[0].message
