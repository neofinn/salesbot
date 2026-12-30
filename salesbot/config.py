"""Settings loaded from environment variables (see .env.example)."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _env_list(name: str) -> list[str]:
    return [item.strip() for item in _env(name).split(",") if item.strip()]


def pick_default_model(settings: Settings) -> str:
    """Best available model for the staff: Claude API key, then the Claude Code CLI,
    then any other provider with a key, else Claude via the API."""
    if settings.anthropic_api_key:
        return f"anthropic:{settings.anthropic_model}"
    if shutil.which(_env("CLAUDE_CLI", "claude")):
        return "claude_code"
    for provider in ("openrouter", "openai", "xai", "gemini", "groq"):
        if getattr(settings, f"{provider}_api_key"):
            return f"{provider}:{getattr(settings, f'{provider}_model')}"
    return Settings.default_model


@dataclass
class Settings:
    # Model used by the built-in staff (manager, HR, recruiter) and as the
    # default for newly hired bots. Format: "<provider>:<model>".
    default_model: str = "anthropic:claude-opus-5-5"
    # Per-provider default models, used when a spec names only the provider.
    anthropic_model: str = "claude-opus-5-5"
    openai_model: str = "gpt-5"
    xai_model: str = "grok-4"
    gemini_model: str = "gemini-2.5-pro"
    openrouter_model: str = "openrouter/auto"
    groq_model: str = "openai/gpt-oss-120b"
    ollama_model: str = "qwen3.5:9b"
    # "default" lets the Claude Code CLI pick its own model.
    claude_code_model: str = "default"

    anthropic_api_key: str = ""
    openai_api_key: str = ""
    xai_api_key: str = ""
    gemini_api_key: str = ""
    openrouter_api_key: str = ""
    groq_api_key: str = ""
    # A local Ollama server (e.g. http://127.0.0.1:11434) for free self-hosted models such as Qwen.
    ollama_url: str = ""
    # API router: comma-separated model chain, tried in order. Empty = the free API hunter's chain.
    router_models: str = ""
    # "free": free models first, your paid accounts as fallback. "quality": the reverse.
    router_prefer: str = "free"

    telegram_bot_token: str = ""
    # Only these Telegram user IDs may command the team. Empty = nobody.
    telegram_allowed_user_ids: list[str] = field(default_factory=list)

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""

    brave_api_key: str = ""
    github_token: str = ""

    # OpenClaw (formerly Clawdbot) Gateway with its OpenAI-compatible HTTP endpoint enabled.
    openclaw_url: str = ""
    openclaw_token: str = ""
    openclaw_agent: str = "main"
    openclaw_timeout: int = 300

    # Web app: a shared access token is required unless bound to localhost.
    web_token: str = ""
    web_host: str = "127.0.0.1"
    web_port: int = 8000

    # The address phones use to reach this server (https://...), for app links and native apps.
    public_url: str = ""

    # Freight brokerage details, printed on every freight email. Emails wait until all are filled in.
    freight_company: str = ""
    freight_address: str = ""
    freight_contact: str = ""
    freight_authority: str = ""
    freight_daily_emails: int = 50

    data_dir: str = "data"
    # When true, emails and SMS are queued for human approval instead of sent.
    require_approval: bool = True
    auto_refine: bool = True  # Prompt Converter rewrites each message before the Manager sees it
    max_agent_steps: int = 12
    # True when SALESBOT_DEFAULT_MODEL is unset, so the staff model follows
    # whichever provider is connected.
    default_model_auto: bool = False

    @classmethod
    def from_env(cls) -> Settings:
        settings = cls(
            default_model=_env("SALESBOT_DEFAULT_MODEL", cls.default_model),
            default_model_auto=not _env("SALESBOT_DEFAULT_MODEL"),
            anthropic_model=_env("ANTHROPIC_MODEL", cls.anthropic_model),
            openai_model=_env("OPENAI_MODEL", cls.openai_model),
            xai_model=_env("XAI_MODEL", cls.xai_model),
            gemini_model=_env("GEMINI_MODEL", cls.gemini_model),
            openrouter_model=_env("OPENROUTER_MODEL", cls.openrouter_model),
            groq_model=_env("GROQ_MODEL", cls.groq_model),
            ollama_model=_env("OLLAMA_MODEL", cls.ollama_model),
            claude_code_model=_env("CLAUDE_CODE_MODEL", cls.claude_code_model),
            anthropic_api_key=_env("ANTHROPIC_API_KEY"),
            openai_api_key=_env("OPENAI_API_KEY"),
            xai_api_key=_env("XAI_API_KEY"),
            gemini_api_key=_env("GEMINI_API_KEY"),
            openrouter_api_key=_env("OPENROUTER_API_KEY"),
            groq_api_key=_env("GROQ_API_KEY"),
            ollama_url=_env("OLLAMA_URL"),
            router_models=_env("ROUTER_MODELS"),
            router_prefer=_env("ROUTER_PREFER", "free").lower(),
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_allowed_user_ids=_env_list("TELEGRAM_ALLOWED_USER_IDS"),
            smtp_host=_env("SMTP_HOST"),
            smtp_port=int(_env("SMTP_PORT", "587")),
            smtp_user=_env("SMTP_USER"),
            smtp_password=_env("SMTP_PASSWORD"),
            smtp_from=_env("SMTP_FROM"),
            twilio_account_sid=_env("TWILIO_ACCOUNT_SID"),
            twilio_auth_token=_env("TWILIO_AUTH_TOKEN"),
            twilio_from_number=_env("TWILIO_FROM_NUMBER"),
            brave_api_key=_env("BRAVE_API_KEY"),
            github_token=_env("GITHUB_TOKEN"),
            openclaw_url=_env("OPENCLAW_URL"),
            openclaw_token=_env("OPENCLAW_TOKEN"),
            openclaw_agent=_env("OPENCLAW_AGENT", cls.openclaw_agent),
            openclaw_timeout=int(_env("OPENCLAW_TIMEOUT", "300")),
            web_token=_env("SALESBOT_WEB_TOKEN"),
            web_host=_env("SALESBOT_WEB_HOST", cls.web_host),
            web_port=int(_env("PORT", _env("SALESBOT_WEB_PORT", "8000"))),
            public_url=_env("SALESBOT_PUBLIC_URL").rstrip("/"),
            freight_company=_env("FREIGHT_COMPANY"),
            freight_address=_env("FREIGHT_ADDRESS"),
            freight_contact=_env("FREIGHT_CONTACT"),
            freight_authority=_env("FREIGHT_AUTHORITY"),
            freight_daily_emails=int(_env("FREIGHT_DAILY_EMAILS", "50")),
            data_dir=_env("SALESBOT_DATA_DIR", cls.data_dir),
            require_approval=_env_bool("SALESBOT_REQUIRE_APPROVAL", True),
            auto_refine=_env_bool("SALESBOT_AUTO_REFINE", True),
            max_agent_steps=int(_env("SALESBOT_MAX_AGENT_STEPS", "12")),
        )
        if settings.default_model_auto:
            settings.default_model = pick_default_model(settings)
        return settings
