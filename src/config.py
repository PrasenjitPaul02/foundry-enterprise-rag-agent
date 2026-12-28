import logging
import os

from dotenv import load_dotenv

load_dotenv()


class Config:
    FOUNDRY_PROJECT_ENDPOINT: str = os.getenv("FOUNDRY_PROJECT_ENDPOINT", "")
    MODEL_DEPLOYMENT_NAME: str = os.getenv("MODEL_DEPLOYMENT_NAME", "gpt-4o")
    AGENT_NAME: str = os.getenv("AGENT_NAME", "enterprise-rag-agent")

    AI_SEARCH_CONNECTION_ID: str = os.getenv("AI_SEARCH_CONNECTION_ID", "")
    AI_SEARCH_INDEX_NAME: str = os.getenv("AI_SEARCH_INDEX_NAME", "")

    MCP_SERVER_LABEL: str = os.getenv("MCP_SERVER_LABEL", "azure-sql-mcp")
    MCP_SERVER_URL: str = os.getenv("MCP_SERVER_URL", "")
    MCP_CONNECTION_ID: str = os.getenv("MCP_CONNECTION_ID", "")

    CONTENT_SAFETY_ENDPOINT: str = os.getenv("CONTENT_SAFETY_ENDPOINT", "")
    CONTENT_SAFETY_KEY: str = os.getenv("CONTENT_SAFETY_KEY", "")
    CONTENT_SAFETY_THRESHOLD: int = int(os.getenv("CONTENT_SAFETY_THRESHOLD", "2"))

    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

    @classmethod
    def content_safety_configured(cls) -> bool:
        if cls.CONTENT_SAFETY_ENDPOINT and cls.CONTENT_SAFETY_KEY:
            return True
        # Fail fast on partial config instead of silently disabling Azure Content Safety.
        if cls.CONTENT_SAFETY_ENDPOINT or cls.CONTENT_SAFETY_KEY:
            raise ValueError(
                "Set both CONTENT_SAFETY_ENDPOINT and CONTENT_SAFETY_KEY, or leave both empty."
            )
        return False


def configure_logging(level: str | None = None) -> None:
    logging.basicConfig(
        level=(level or Config.LOG_LEVEL).upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )
