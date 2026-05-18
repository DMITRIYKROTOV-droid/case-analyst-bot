"""Client for the RouterAI chat completions endpoint."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import requests

from config import Settings

logger = logging.getLogger("case_analyst_bot.llm")

SYSTEM_PROMPT = (
    "Ты — опытный юрист-аналитик. Твоя задача — провести сравнительный анализ "
    "юридического кейса и текста договора и выявить РАЗРЫВЫ (несоответствия, "
    "противоречия, пробелы, риски) между пунктами договора и положениями кейса.\n\n"
    "Кейс описывает нормативную цепочку (Конституция / ГК РФ / правила страхования), "
    "предмет анализа, гипотезу о несоразмерности и ожидаемые права страхователя. "
    "Договор — это конкретный юридический документ, условия которого нужно сопоставить "
    "с требованиями и ожиданиями из кейса.\n\n"
    "Отвечай СТРОГО в формате JSON без пояснений и markdown-обёрток."
)

USER_PROMPT_TEMPLATE = """Проведи анализ разрывов между пунктами договора и пунктами кейса.

=== ТЕКСТ КЕЙСА ===
{case_text}

=== ТЕКСТ ДОГОВОРА ===
{contract_text}

Верни ответ СТРОГО в следующем JSON-формате (без пояснений, без markdown, без ```):

{{
  "case_summary": "краткое резюме кейса (2–4 предложения)",
  "contract_summary": "краткое резюме договора (2–4 предложения)",
  "checklist": [
    {{
      "case_point": "конкретный пункт / требование / ожидание из кейса",
      "contract_point": "соответствующий пункт договора или 'не урегулировано'",
      "gap": "описание разрыва (несоответствие / пробел / противоречие / риск)",
      "severity": "высокая | средняя | низкая",
      "recommendation": "что изменить или уточнить в договоре"
    }}
  ],
  "overall_conclusion": "общий вывод: насколько договор соответствует кейсу, основные зоны риска"
}}

Требования:
- Верни от 5 до 15 пунктов в checklist.
- Каждый пункт case_point должен быть основан на реальных положениях кейса.
- Если в договоре пункт отсутствует — явно укажи это в contract_point.
- Severity оценивай по потенциальному влиянию на права страхователя/стороны.
- Весь текст — на русском языке.
- Ответ должен быть валидным JSON."""


def _extract_json(raw: str) -> dict[str, Any]:
    """Extract JSON object from a model response, tolerating markdown fencing."""
    raw = raw.strip()
    # Strip markdown fences if present.
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", raw, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()

    # First try direct parse.
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Fallback: greedy search for the outermost JSON object.
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = raw[start : end + 1]
        return json.loads(candidate)

    raise ValueError("LLM response did not contain valid JSON:\n" + raw[:500])


def analyze_gaps(case_text: str, contract_text: str, settings: Settings) -> dict[str, Any]:
    """Call the LLM and return a parsed gap-analysis dictionary."""
    url = settings.llm_url
    headers = {
        "Authorization": f"Bearer {settings.routerai_api_key}",
        "Content-Type": "application/json",
    }

    user_content = USER_PROMPT_TEMPLATE.format(
        case_text=case_text,
        contract_text=contract_text,
    )

    payload = {
        "model": settings.llm_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.2,
    }

    proxies = None
    if settings.llm_proxy:
        proxies = {"http": settings.llm_proxy, "https": settings.llm_proxy}

    # Retry on transient network errors (SSL EOF, read timeouts, connection reset).
    max_attempts = 3
    last_exc: Exception | None = None
    response: requests.Response | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=settings.llm_timeout,
                proxies=proxies,
            )
            response.raise_for_status()
            break
        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.SSLError,
        ) as exc:
            last_exc = exc
            if attempt == max_attempts:
                raise RuntimeError(
                    f"LLM request failed after {max_attempts} attempts: {exc}"
                ) from exc
            backoff = 2 ** attempt
            logger.warning(
                "LLM request attempt %d/%d failed (%s). Retrying in %ds…",
                attempt, max_attempts, exc, backoff,
            )
            time.sleep(backoff)
        except requests.exceptions.HTTPError as exc:
            # Retry only on 5xx / 429; otherwise surface the error immediately.
            status = exc.response.status_code if exc.response is not None else None
            if status and (status >= 500 or status == 429) and attempt < max_attempts:
                last_exc = exc
                backoff = 2 ** attempt
                logger.warning(
                    "LLM HTTP %s on attempt %d/%d. Retrying in %ds…",
                    status, attempt, max_attempts, backoff,
                )
                time.sleep(backoff)
                continue
            raise

    assert response is not None  # for type checkers
    result = response.json()

    try:
        content = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(
            f"Unexpected LLM response structure: {json.dumps(result)[:500]}"
        ) from exc

    parsed = _extract_json(content)

    # Defensive defaults to keep downstream code simple.
    parsed.setdefault("case_summary", "")
    parsed.setdefault("contract_summary", "")
    parsed.setdefault("checklist", [])
    parsed.setdefault("overall_conclusion", "")
    return parsed
