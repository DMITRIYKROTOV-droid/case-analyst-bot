"""Configuration loader for the Case Analyst Bot."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    telegram_token: str
    routerai_api_key: str
    llm_model: str
    llm_url: str = "https://routerai.ru/api/v1/chat/completions"

    # Max characters of a document we pass to the LLM to control context size.
    max_doc_chars: int = 40000
    # Request timeout in seconds for the LLM call.
    llm_timeout: int = 300
    # Optional proxy for Telegram API calls (e.g. socks5h://user:pass@host:1080
    # or http://host:port). Useful when api.telegram.org is blocked.
    telegram_proxy: Optional[str] = None
    # Optional proxy for outbound LLM calls.
    llm_proxy: Optional[str] = None


def _opt(name: str) -> Optional[str]:
    value = os.getenv(name, "").strip()
    return value or None


def load_settings() -> Settings:
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    routerai_api_key = os.getenv("ROUTERAI_API_KEY", "").strip()
    llm_model = os.getenv("LLM_MODEL", "deepseek/deepseek-v4-pro").strip()

    if not telegram_token:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN is not set. Copy .env.example to .env and fill it."
        )
    if not routerai_api_key:
        raise RuntimeError(
            "ROUTERAI_API_KEY is not set. Copy .env.example to .env and fill it."
        )

    # A single HTTPS_PROXY/ALL_PROXY variable can be used as a fallback for both.
    env_fallback_proxy = _opt("HTTPS_PROXY") or _opt("ALL_PROXY")

    telegram_proxy = _opt("TELEGRAM_PROXY") or env_fallback_proxy
    llm_proxy = _opt("LLM_PROXY") or env_fallback_proxy

    llm_timeout_raw = _opt("LLM_TIMEOUT")
    try:
        llm_timeout = int(llm_timeout_raw) if llm_timeout_raw else 300
    except ValueError:
        llm_timeout = 300

    return Settings(
        telegram_token=telegram_token,
        routerai_api_key=routerai_api_key,
        llm_model=llm_model,
        telegram_proxy=telegram_proxy,
        llm_proxy=llm_proxy,
        llm_timeout=llm_timeout,
    )
