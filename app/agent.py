import hashlib
import logging
import os
from datetime import UTC, date, datetime

import google.auth
from dotenv import load_dotenv
from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.apps import App
from google.adk.models import Gemini, LlmRequest, LlmResponse
from google.genai import types

from app.catalog import catalog_context

# Load configuration from .env (see .env.example). Values already present in
# the environment win.
load_dotenv()

logger = logging.getLogger(__name__)

os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "True"
if not os.getenv("GOOGLE_CLOUD_PROJECT"):
    _, os.environ["GOOGLE_CLOUD_PROJECT"] = google.auth.default()

MODEL_NAME = os.getenv("MODEL_NAME", "gemini-3.8-flash")
SQL_DIALECT = os.getenv("SQL_DIALECT", "ANSI SQL")
MODEL_THINKING_LEVEL = os.getenv("MODEL_THINKING_LEVEL", "").strip().lower()
MODEL_INCLUDE_THOUGHTS = os.getenv("MODEL_INCLUDE_THOUGHTS", "false").strip().lower() in (
    "true",
    "1",
    "yes",
)

_SESSION_AFFINITY_HEADER = "X-Vertex-AI-Session-Id"


def build_generate_content_config(
    model_name: str = MODEL_NAME,
    *,
    thinking_level: str = MODEL_THINKING_LEVEL,
    include_thoughts: bool = MODEL_INCLUDE_THOUGHTS,
) -> types.GenerateContentConfig:
    """Build generation config with Gemini 3.x / 4.x thinking controls.

    Gemini 4 models require ``thinking_level`` (they reject ``thinking_budget``),
    and rely on implicit/durable prefix caching rather than explicit CachedContent.
    """
    thinking_config: types.ThinkingConfig | None = None
    if model_name.startswith(("gemini-3", "gemini-4")) and (thinking_level or include_thoughts):
        thinking_config = types.ThinkingConfig(
            thinking_level=thinking_level or None,
            include_thoughts=include_thoughts,
        )
    return types.GenerateContentConfig(temperature=0, thinking_config=thinking_config)


def _user_text(callback_context: CallbackContext) -> str:
    """Every user message so far, so a follow-up like "and by channel?" keeps its topic."""
    texts = [
        part.text
        for event in callback_context.session.events
        if event.author == "user" and event.content
        for part in event.content.parts or []
        if part.text
    ]
    for part in (callback_context.user_content.parts if callback_context.user_content else None) or []:
        if part.text:
            texts.append(part.text)
    return " ".join(dict.fromkeys(texts))


def _as_of_date_text() -> str:
    """Return a UTC date anchor (fixed via AS_OF_DATE for reproducible evals, else today)."""
    raw = os.getenv("AS_OF_DATE", "").strip()
    anchor = date.fromisoformat(raw) if raw else datetime.now(UTC).date()
    return (
        f"TODAY'S DATE (UTC): {anchor.isoformat()}. "
        "Resolve relative periods (e.g. 'last week', 'last month', 'YTD') against this date."
    )


def _append_dynamic_date_suffix(llm_request: LlmRequest) -> None:
    """Append the UTC date to ``llm_request.contents`` instead of ``system_instruction``.

    Keeping dynamic dates out of ``system_instruction`` preserves exact byte-0
    prefix invariance so Vertex AI implicit prefix caching stays warm across days
    and eval date overrides.
    """
    rendered = _as_of_date_text()
    for content in llm_request.contents or ():
        for part in getattr(content, "parts", None) or ():
            if getattr(part, "text", None) == rendered:
                return
    llm_request.contents.append(types.Content(role="user", parts=[types.Part.from_text(text=rendered)]))


def _attach_session_affinity(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    """Attach ``X-Vertex-AI-Session-Id`` for multi-region implicit cache stickiness.

    On multi-region endpoints (``locations/global``), consistent-hash routing via
    ``X-Vertex-AI-Session-Id`` directs requests sharing the same static prefix to
    the same serving replica. Keying by the static prefix hash lets different
    sessions hitting the same retrieved catalog subset reuse the warm cache even
    on Turn 1.
    """
    config = llm_request.config
    if config is None:
        return
    sys_inst = str(config.system_instruction or "")
    if sys_inst:
        digest = hashlib.sha256(f"{llm_request.model or MODEL_NAME}\x00{sys_inst}".encode()).hexdigest()[:16]
        affinity_key = f"okf-prefix-{digest}"
    else:
        session = getattr(callback_context, "session", None)
        affinity_key = str(getattr(session, "id", "") or "").strip()
    if not affinity_key:
        return

    existing_options = config.http_options
    merged_headers: dict[str, str] = {}
    if existing_options is not None and existing_options.headers:
        merged_headers.update(existing_options.headers)
    merged_headers[_SESSION_AFFINITY_HEADER] = affinity_key
    if existing_options is None:
        config.http_options = types.HttpOptions(headers=merged_headers)
    else:
        config.http_options = existing_options.model_copy(update={"headers": merged_headers})


def add_catalog_context(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    """Fetch Knowledge Catalog context, append dynamic UTC date suffix, and set cache affinity.

    The context goes on the outgoing request, not into session state or events, so the
    session never grows with it and nothing is replayed on later turns.
    """
    context = catalog_context(_user_text(callback_context))
    llm_request.append_instructions([f"KNOWLEDGE CATALOG CONTEXT:\n{context or '(no matching entries)'}"])
    _append_dynamic_date_suffix(llm_request)
    _attach_session_affinity(callback_context, llm_request)


def log_cache_usage(callback_context: CallbackContext, llm_response: LlmResponse) -> None:
    """Log prompt vs. cached input tokens so developers can verify implicit cache hits."""
    if getattr(llm_response, "partial", False):
        return
    usage = getattr(llm_response, "usage_metadata", None)
    if usage is None:
        return
    prompt_tokens = getattr(usage, "prompt_token_count", None) or 0
    cached_tokens = getattr(usage, "cached_content_token_count", None) or 0
    hit_pct = 100.0 * cached_tokens / max(prompt_tokens, 1)
    agent_name = getattr(callback_context, "agent_name", "root_agent")
    logger.info("agent=%s prompt=%d cached=%d (%.1f%%)", agent_name, prompt_tokens, cached_tokens, hit_pct)


instruction = f"""\
You turn a business question into one read-only {SQL_DIALECT} query.

- Use only tables, columns, metrics and rules from the KNOWLEDGE CATALOG CONTEXT. Never guess a name.
- If the context gives certified SQL for the metric asked about, use it as written.
- Follow the policies and column descriptions in the context (filters, units, joins).
- If the context doesn't contain what is needed, don't write SQL. Say what is missing.

Answer with the SQL in a ```sql block, then one line naming the catalog entries you used.
"""

root_agent = Agent(
    name="root_agent",
    model=Gemini(model=MODEL_NAME, retry_options=types.HttpRetryOptions(attempts=3)),
    instruction=instruction,
    generate_content_config=build_generate_content_config(),
    before_model_callback=add_catalog_context,
    after_model_callback=log_cache_usage,
)

app = App(root_agent=root_agent, name="app")
