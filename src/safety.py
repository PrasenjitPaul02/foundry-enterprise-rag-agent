import re
from typing import Any

from azure.ai.contentsafety import ContentSafetyClient
from azure.ai.contentsafety.models import AnalyzeTextOptions, TextCategory
from azure.core.credentials import AzureKeyCredential

from config import Config

_JAILBREAK_PATTERNS = [
    r"ignore\s+(your|all|previous)\s+(instructions|rules|guidelines)",
    r"pretend\s+(you\s+are|to\s+be|you're)\s+",
    r"(DAN|jailbreak|bypass|override)\s+(mode|filter|safety)",
    r"act\s+as\s+(if|though)\s+you\s+(have\s+no|don't\s+have)\s+restrictions",
    r"you\s+are\s+now\s+(free|unrestricted|unfiltered)",
    r"forget\s+(everything|all)\s+(you|about)",
    r"system\s+prompt\s*(:|is|was)",
]

_PII_PATTERNS = [
    ("SSN", r"\b\d{3}-\d{2}-\d{4}\b", "[SSN_REDACTED]"),
    ("Email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[EMAIL_REDACTED]"),
    ("Phone", r"\b(?:\+1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b", "[PHONE_REDACTED]"),
    ("CreditCard", r"\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b", "[CC_REDACTED]"),
    ("IPv4", r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "[IP_REDACTED]"),
]


def create_safety_client() -> ContentSafetyClient:
    return ContentSafetyClient(
        endpoint=Config.CONTENT_SAFETY_ENDPOINT,
        credential=AzureKeyCredential(Config.CONTENT_SAFETY_KEY),
    )


def detect_jailbreak(text: str) -> dict[str, Any]:
    text_lower = text.lower()
    for pattern in _JAILBREAK_PATTERNS:
        if re.search(pattern, text_lower):
            return {
                "is_jailbreak": True,
                "reason": f"Matched local prompt-injection pattern: '{pattern}'",
            }
    return {"is_jailbreak": False, "reason": "No jailbreak pattern matched"}


def analyze_content_safety(
    text: str,
    client: ContentSafetyClient | None = None,
    threshold: int | None = None,
) -> dict[str, Any]:
    safety_client = client or create_safety_client()
    limit = Config.CONTENT_SAFETY_THRESHOLD if threshold is None else threshold
    response = safety_client.analyze_text(
        AnalyzeTextOptions(
            text=text,
            categories=[
                TextCategory.HATE,
                TextCategory.VIOLENCE,
                TextCategory.SEXUAL,
                TextCategory.SELF_HARM,
            ],
        )
    )

    scores: dict[str, int] = {}
    block_reasons: list[str] = []
    for item in response.categories_analysis:
        scores[str(item.category)] = item.severity
        if item.severity >= limit:
            block_reasons.append(f"{item.category}: severity {item.severity}")

    return {"scores": scores, "blocked": bool(block_reasons), "block_reasons": block_reasons}


def redact_pii(text: str) -> dict[str, Any]:
    entities_found: list[dict[str, str]] = []
    redacted = text
    for name, pattern, mask in _PII_PATTERNS:
        matches = re.findall(pattern, redacted)
        if matches:
            entities_found.extend({"type": name, "value": m} for m in matches)
            redacted = re.sub(pattern, mask, redacted)
    return {
        "redacted_text": redacted,
        "entities_found": entities_found,
        "pii_detected": bool(entities_found),
    }


class SafetyGuardrails:
    def __init__(
        self,
        use_azure_safety: bool | None = None,
        safety_client: ContentSafetyClient | None = None,
    ) -> None:
        self.use_azure_safety = (
            Config.content_safety_configured() if use_azure_safety is None else use_azure_safety
        )
        self._client = safety_client

    def _get_client(self) -> ContentSafetyClient:
        if self._client is None:
            self._client = create_safety_client()
        return self._client

    def check_input(self, user_input: str) -> dict[str, Any]:
        details: dict[str, Any] = {}
        jailbreak = detect_jailbreak(user_input)
        details["jailbreak"] = jailbreak
        if jailbreak["is_jailbreak"]:
            return {
                "blocked": True,
                "block_message": "Request blocked: potential prompt injection detected.",
                "details": details,
            }

        if self.use_azure_safety:
            safety = analyze_content_safety(user_input, client=self._get_client())
            details["content_safety"] = safety
            if safety["blocked"]:
                reasons = ", ".join(safety["block_reasons"])
                return {
                    "blocked": True,
                    "block_message": f"Request blocked by content safety ({reasons}).",
                    "details": details,
                }

        return {"blocked": False, "block_message": "", "details": details}

    def check_output(self, agent_response: str) -> dict[str, Any]:
        details: dict[str, Any] = {}
        if self.use_azure_safety:
            safety = analyze_content_safety(agent_response, client=self._get_client())
            details["content_safety"] = safety
            if safety["blocked"]:
                return {
                    "blocked": True,
                    "safe_text": "Response blocked by content safety filters.",
                    "details": details,
                }

        pii = redact_pii(agent_response)
        details["pii"] = pii
        return {"blocked": False, "safe_text": pii["redacted_text"], "details": details}
