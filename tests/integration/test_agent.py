import os

import pytest
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types


def _has_gcp_credentials() -> bool:
    try:
        import google.auth

        google.auth.default()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _has_gcp_credentials(), reason="ADC required for the live Gemini call")
def test_agent_writes_sql() -> None:
    """Knowledge Catalog is stubbed (INTEGRATION_TEST=TRUE); Gemini is called for real."""
    os.environ["INTEGRATION_TEST"] = "TRUE"
    from app.agent import root_agent

    session_service = InMemorySessionService()
    session = session_service.create_session_sync(user_id="test_user", app_name="test")
    runner = Runner(agent=root_agent, session_service=session_service, app_name="test")
    message = types.Content(role="user", parts=[types.Part.from_text(text="How many orders are there?")])

    text = "".join(
        part.text or ""
        for event in runner.run(new_message=message, user_id="test_user", session_id=session.id)
        if event.content
        for part in event.content.parts or []
    )
    assert "acme.sales.orders" in text
