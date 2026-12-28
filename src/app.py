import logging
from contextlib import asynccontextmanager
from typing import Any

from azure.core.exceptions import HttpResponseError, ServiceRequestError
from fastapi import FastAPI, HTTPException
from openai import OpenAIError
from pydantic import BaseModel, Field

from agent import create_bound_openai_client, run_agent_conversation
from config import configure_logging
from safety import SafetyGuardrails

logger = logging.getLogger(__name__)


class AskRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None


class AskResponse(BaseModel):
    answer: str
    conversation_id: str | None = None
    blocked: bool = False


def create_app(
    openai_client: Any | None = None,
    guardrails: SafetyGuardrails | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        configure_logging()
        yield

    app = FastAPI(title="foundry-enterprise-rag-agent", version="0.1.0", lifespan=lifespan)
    app.state.openai_client = openai_client
    app.state.guardrails = guardrails

    def _get_guardrails() -> SafetyGuardrails:
        if app.state.guardrails is None:
            app.state.guardrails = SafetyGuardrails()
        return app.state.guardrails

    def _get_openai_client() -> Any:
        # Lazily create/bind the Foundry agent once instead of creating a new version per request.
        if app.state.openai_client is None:
            app.state.openai_client = create_bound_openai_client()
        return app.state.openai_client

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # Plain def runs blocking Azure SDK calls in FastAPI's threadpool without stalling the loop.
    @app.post("/ask", response_model=AskResponse)
    def ask(body: AskRequest) -> AskResponse:
        safety = _get_guardrails()
        try:
            input_check = safety.check_input(body.query)
        except (HttpResponseError, ServiceRequestError, TimeoutError) as exc:
            logger.error("Input safety check failed: %s", exc)
            raise HTTPException(status_code=503, detail="Safety service unavailable.") from exc

        if input_check["blocked"]:
            logger.info("Blocked input request")
            return AskResponse(
                answer=input_check["block_message"],
                conversation_id=body.conversation_id,
                blocked=True,
            )

        try:
            client = _get_openai_client()
            raw_answer, conv_id = run_agent_conversation(
                client, body.query, body.conversation_id
            )
            output_check = safety.check_output(raw_answer)
        except (HttpResponseError, ServiceRequestError, OpenAIError, TimeoutError) as exc:
            logger.error("Agent or output safety request failed: %s", exc)
            raise HTTPException(status_code=503, detail="Upstream Azure service failed.") from exc

        if output_check["blocked"]:
            logger.info("Blocked output response (conversation_id=%s)", conv_id)
        return AskResponse(
            answer=output_check["safe_text"],
            conversation_id=conv_id,
            blocked=output_check["blocked"],
        )

    return app


app = create_app()
