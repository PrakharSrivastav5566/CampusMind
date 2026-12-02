"""Centralized Groq LLM service using the official groq Python SDK with usage tracking."""

from dataclasses import dataclass
import json
import re
import time
from typing import Any
import uuid
from groq import Groq
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.models import LLMUsageRecord

logger = get_logger(__name__)

_VALID_REASONING_EFFORTS = {"low", "medium", "high"}
_SECRET_REDACT_RE = re.compile(
    r"(?:gsk_[0-9A-Za-z_-]{8,}|AIza[0-9A-Za-z_-]{10,}|AQ\.[0-9A-Za-z_-]{10,}|Bearer\s+[0-9A-Za-z._-]+|key=[^&\s'\"]+)"
)


def _sanitize_error_text(text: str, limit: int = 240) -> str:
    """Redact credential-like tokens and normalize whitespace before logging."""
    cleaned = _SECRET_REDACT_RE.sub("[REDACTED]", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def _format_llm_exception(exc: Exception) -> str:
    """Extract sanitized error class, HTTP status code, and API error details."""
    exc_name = type(exc).__name__
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    api_status = getattr(exc, "status", None)

    api_message = getattr(exc, "message", None)
    body = getattr(exc, "body", None)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err_obj = body["error"]
        api_message = err_obj.get("message") or api_message
        api_status = err_obj.get("type") or err_obj.get("code") or api_status

    raw_msg = api_message if isinstance(api_message, str) and api_message.strip() else str(exc)
    clean_msg = _sanitize_error_text(raw_msg)

    status_parts = [str(p) for p in (status_code, api_status) if p is not None and str(p).strip()]
    prefix = f"{exc_name} ({' '.join(status_parts)})" if status_parts else exc_name
    return f"{prefix}: {clean_msg}" if clean_msg else prefix


class LLMUnavailableError(RuntimeError):
    """Raised when the configured LLM provider cannot be called (missing key, API error, or empty output)."""


@dataclass
class LLMResponse:
    """Normalized response returned by the centralized LLM service."""

    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int


class CentralizedLLMService:
    """Single gateway for all Groq LLM requests with PostgreSQL usage logging."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: Groq | None = None

    def _get_client(self) -> Groq:
        if not self.settings.has_valid_llm_key:
            raise LLMUnavailableError(
                "GROQ_API_KEY is not configured. Add a valid Groq API key in .env to enable AI generation."
            )
        if self._client is None:
            self._client = Groq(api_key=self.settings.groq_api_key.strip())
        return self._client

    def _resolved_reasoning_effort(self) -> str:
        effort = (self.settings.groq_reasoning_effort or "low").strip().lower()
        return effort if effort in _VALID_REASONING_EFFORTS else "low"

    def _record_usage(
        self,
        db: Session | None,
        *,
        user_id: uuid.UUID | None,
        agent_name: str,
        operation: str,
        model_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        latency_ms: int,
        success: bool,
        error_message: str | None = None,
    ) -> None:
        if db is None:
            return
        try:
            record = LLMUsageRecord(
                user_id=user_id,
                agent_name=agent_name,
                operation=operation,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                latency_ms=latency_ms,
                success=success,
                error_message=error_message[:500] if error_message else None,
            )
            db.add(record)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning("Failed to record LLM usage metric: %s", exc)

    def generate_text(
        self,
        *,
        prompt: str,
        system_instruction: str,
        agent_name: str,
        operation: str,
        db: Session | None = None,
        user_id: uuid.UUID | None = None,
        temperature: float = 0.3,
        max_output_tokens: int = 1200,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Execute a Groq chat completion request and log token/latency usage."""
        model_name = self.settings.groq_model
        start = time.perf_counter()

        try:
            client = self._get_client()
            kwargs: dict[str, Any] = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
                "temperature": temperature,
                "max_completion_tokens": max_output_tokens,
                "reasoning_effort": self._resolved_reasoning_effort(),
                "include_reasoning": False,
            }
            if response_format is not None:
                kwargs["response_format"] = response_format

            response = client.chat.completions.create(**kwargs)
            latency_ms = int((time.perf_counter() - start) * 1000)

            usage = getattr(response, "usage", None)
            prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            total_tokens = int(
                getattr(usage, "total_tokens", 0) or (prompt_tokens + completion_tokens)
            )

            choices = getattr(response, "choices", None) or []
            message = getattr(choices[0], "message", None) if choices else None
            raw_content = getattr(message, "content", None)
            text = raw_content.strip() if isinstance(raw_content, str) else ""
            if not text:
                raise LLMUnavailableError("Groq returned an empty response.")

            self._record_usage(
                db,
                user_id=user_id,
                agent_name=agent_name,
                operation=operation,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                latency_ms=latency_ms,
                success=True,
            )
            return LLMResponse(
                text=text,
                model=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                latency_ms=latency_ms,
            )
        except LLMUnavailableError as exc:
            latency_ms = int((time.perf_counter() - start) * 1000)
            self._record_usage(
                db,
                user_id=user_id,
                agent_name=agent_name,
                operation=operation,
                model_name=model_name,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                latency_ms=latency_ms,
                success=False,
                error_message=_sanitize_error_text(str(exc)),
            )
            raise
        except Exception as exc:
            latency_ms = int((time.perf_counter() - start) * 1000)
            safe_error = _format_llm_exception(exc)
            logger.error("LLM API error in %s.%s: %s", agent_name, operation, safe_error)
            self._record_usage(
                db,
                user_id=user_id,
                agent_name=agent_name,
                operation=operation,
                model_name=model_name,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                latency_ms=latency_ms,
                success=False,
                error_message=safe_error,
            )
            raise LLMUnavailableError(f"LLM request failed: {safe_error}") from exc

    def generate_json(
        self,
        *,
        prompt: str,
        system_instruction: str,
        agent_name: str,
        operation: str,
        db: Session | None = None,
        user_id: uuid.UUID | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 1600,
    ) -> tuple[dict[str, Any], LLMResponse]:
        """Request structured JSON from Groq and parse cleanly."""
        json_instruction = (
            f"{system_instruction}\n\n"
            "Return ONLY a single valid JSON object matching the requested schema. Do not wrap in markdown fences."
        )
        json_prompt = (
            prompt
            if "json" in prompt.lower()
            else f"{prompt}\n\nRespond strictly with a valid JSON object."
        )
        llm_resp = self.generate_text(
            prompt=json_prompt,
            system_instruction=json_instruction,
            agent_name=agent_name,
            operation=operation,
            db=db,
            user_id=user_id,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            response_format={"type": "json_object"},
        )
        raw = llm_resp.text.strip()
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                raise LLMUnavailableError("AI service returned non-JSON structured output.")
            try:
                parsed = json.loads(match.group(0))
            except json.JSONDecodeError as exc:
                raise LLMUnavailableError("AI service returned invalid JSON structured output.") from exc
        return parsed, llm_resp


_llm_service = CentralizedLLMService()


def get_llm_service() -> CentralizedLLMService:
    """Return shared centralized LLM service instance."""
    return _llm_service
