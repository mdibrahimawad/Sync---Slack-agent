from __future__ import annotations

import json
import logging
import time
from typing import TypeVar

from openai import OpenAI
from pydantic import BaseModel, ValidationError

from config import ConfigError, LlmSettings, load_llm_settings


T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger(__name__)
LLM_TIMEOUT_SECONDS = 15.0


class LlmSmokeResponse(BaseModel):
    ok: bool
    message: str


def create_client(settings: LlmSettings) -> OpenAI:
    return OpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=LLM_TIMEOUT_SECONDS,
    )


def _extract_json(raw: str) -> object:
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("LLM response did not contain a JSON object")
    return json.loads(raw[start : end + 1])


def chat_json(
    prompt: str,
    schema_model: type[T],
    settings: LlmSettings | None = None,
    client: OpenAI | None = None,
) -> T | None:
    """Call the configured model, parse and validate JSON, retrying once."""
    active_settings = settings or load_llm_settings()
    active_client = client or create_client(active_settings)

    for attempt in range(2):
        message = prompt
        if attempt == 1:
            message += "\n\nReturn VALID JSON only. No prose."

        started = time.monotonic()
        try:
            response = active_client.chat.completions.create(
                model=active_settings.llm_model,
                messages=[{"role": "user", "content": message}],
                temperature=0,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            raw = response.choices[0].message.content or ""
            data = _extract_json(raw.strip().strip("`"))
            parsed = schema_model.model_validate(data)
            logger.debug(
                "LLM JSON call validated on attempt=%s latency_ms=%s",
                attempt + 1,
                elapsed_ms,
            )
            return parsed
        except (ValueError, json.JSONDecodeError, ValidationError) as exc:
            logger.debug("LLM JSON validation failed on attempt=%s: %s", attempt + 1, exc)
            continue
        except Exception as exc:
            logger.warning("LLM call failed: %s", exc)
            return None

    logger.warning("LLM returned invalid JSON after retry")
    return None


def smoke_test(settings: LlmSettings | None = None) -> LlmSmokeResponse | None:
    active_settings = settings or load_llm_settings()
    prompt = (
        'Return ONLY this JSON object, with no markdown: {"ok": true, '
        '"message": "pong"}'
    )
    return chat_json(prompt, LlmSmokeResponse, settings=active_settings)


def main() -> int:
    try:
        settings = load_llm_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2

    result = smoke_test(settings)
    if result is None:
        print(
            "LM Studio round-trip failed. Start the local server, load a model, "
            f"and confirm LLM_BASE_URL={settings.llm_base_url}."
        )
        return 1

    print(result.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
