import os

import google.auth
from dotenv import load_dotenv
from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.apps import App
from google.adk.models import Gemini, LlmRequest
from google.genai import types

from app.catalog import catalog_context

# Load configuration from .env (see .env.example). Values already present in
# the environment win.
load_dotenv()

os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "True"
if not os.getenv("GOOGLE_CLOUD_PROJECT"):
    _, os.environ["GOOGLE_CLOUD_PROJECT"] = google.auth.default()

MODEL_NAME = os.getenv("MODEL_NAME", "gemini-3.8-flash")
SQL_DIALECT = os.getenv("SQL_DIALECT", "ANSI SQL")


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


def add_catalog_context(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    """Fetch Knowledge Catalog context for the question and add it to this model call only.

    The context goes on the outgoing request, not into session state or events, so the
    session never grows with it and nothing is replayed on later turns.
    """
    context = catalog_context(_user_text(callback_context))
    llm_request.append_instructions([f"KNOWLEDGE CATALOG CONTEXT:\n{context or '(no matching entries)'}"])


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
    generate_content_config=types.GenerateContentConfig(temperature=0),
    before_model_callback=add_catalog_context,
)

app = App(root_agent=root_agent, name="app")
