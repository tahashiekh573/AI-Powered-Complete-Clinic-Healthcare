"""Application configuration loaded from environment variables (.env supported)."""
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "Taha Clinic Management System"
    APP_ENV: str = "development"  # development | demo | production
    SECRET_KEY: str = "change-me-in-production-please-use-a-long-random-string"
    DATABASE_URL: str = "sqlite:///./taha_clinic.db"

    ACCESS_TOKEN_MINUTES: int = 30
    REFRESH_TOKEN_DAYS: int = 1
    REMEMBER_ME_DAYS: int = 30
    COOKIE_SECURE: bool = False
    FRONTEND_URL: str = "http://localhost:3000"
    CORS_ORIGINS: str = "http://localhost:3000"

    UPLOAD_DIR: str = "./uploads"
    MAX_UPLOAD_MB: int = 10

    # Email (SMTP)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""
    SMTP_TLS: bool = True

    # WhatsApp provider: "meta" (official WhatsApp Cloud API, recommended) or "twilio".
    WHATSAPP_PROVIDER: str = "meta"
    META_WA_ACCESS_TOKEN: str = ""
    META_WA_PHONE_NUMBER_ID: str = ""
    META_WA_API_VERSION: str = "v23.0"
    META_WA_TEMPLATE_NAME: str = ""  # approved template with one body variable {{1}}; empty = free-form text (24 h window only)
    META_WA_TEMPLATE_LANG: str = "en"
    DEFAULT_COUNTRY_CODE: str = "92"  # used to convert local numbers like 0300... to 92300...

    # SMS / WhatsApp via Twilio
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_SMS_FROM: str = ""
    TWILIO_WHATSAPP_FROM: str = ""

    # AI
    # AI provider: "openai" or "gemini" (Gemini is used through Google's OpenAI-compatible endpoint).
    AI_PROVIDER: str = "openai"
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-flash-lite-latest"
    # Tried in order when the primary model is overloaded (503) or rate-limited (429).
    GEMINI_FALLBACK_MODELS: str = "gemini-3.1-flash-lite,gemini-3.5-flash"
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    # Natural voice for Taha Bot (Gemini text-to-speech)
    GEMINI_TTS_MODEL: str = "gemini-3.8-flash-tts"
    GEMINI_TTS_FALLBACK_MODELS: str = "gemini-3.1-flash-tts-preview,gemini-2.5-flash-preview-tts"
    GEMINI_TTS_VOICE: str = "Leda"

    # Subscription payment provider (disabled until configured)
    PAYMENT_PROVIDER: str = ""
    PAYMENT_PROVIDER_SECRET: str = ""

    ENABLE_SCHEDULER: bool = True
    SCHEDULER_INTERVAL_SECONDS: int = 60
    REQUIRE_EMAIL_VERIFICATION: bool = False
    LOGIN_MAX_ATTEMPTS: int = 5
    LOGIN_LOCKOUT_MINUTES: int = 15

    @field_validator("DATABASE_URL")
    @classmethod
    def _normalize_db_url(cls, v: str) -> str:
        # Accept Heroku/Render style URLs and force the psycopg3 driver.
        if v.startswith("postgres://"):
            v = "postgresql+psycopg://" + v[len("postgres://"):]
        elif v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://"):]
        return v

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.startswith("sqlite")

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"

    @property
    def email_configured(self) -> bool:
        # A login user without a password cannot authenticate, so treat it as "not configured" (clear setup message).
        return bool(self.SMTP_HOST and self.SMTP_FROM and (self.SMTP_PASSWORD or not self.SMTP_USER))

    @property
    def sms_configured(self) -> bool:
        return bool(self.TWILIO_ACCOUNT_SID and self.TWILIO_AUTH_TOKEN and self.TWILIO_SMS_FROM)

    @property
    def whatsapp_provider(self) -> str:
        return "twilio" if self.WHATSAPP_PROVIDER.strip().lower() == "twilio" else "meta"

    @property
    def whatsapp_configured(self) -> bool:
        if self.whatsapp_provider == "meta":
            return bool(self.META_WA_ACCESS_TOKEN and self.META_WA_PHONE_NUMBER_ID)
        return bool(self.TWILIO_ACCOUNT_SID and self.TWILIO_AUTH_TOKEN and self.TWILIO_WHATSAPP_FROM)

    @property
    def ai_configured(self) -> bool:
        return bool(self.ai_api_key)

    @property
    def ai_provider(self) -> str:
        return "gemini" if self.AI_PROVIDER.strip().lower() == "gemini" else "openai"

    @property
    def ai_provider_label(self) -> str:
        return "Google Gemini" if self.ai_provider == "gemini" else "OpenAI"

    @property
    def ai_api_key(self) -> str:
        return self.GEMINI_API_KEY if self.ai_provider == "gemini" else self.OPENAI_API_KEY

    @property
    def ai_key_var(self) -> str:
        return "GEMINI_API_KEY" if self.ai_provider == "gemini" else "OPENAI_API_KEY"

    @property
    def ai_model(self) -> str:
        return self.GEMINI_MODEL if self.ai_provider == "gemini" else self.OPENAI_MODEL

    @property
    def ai_models(self) -> list[str]:
        extra = [m.strip() for m in self.GEMINI_FALLBACK_MODELS.split(",") if m.strip()] if self.ai_provider == "gemini" else []
        return list(dict.fromkeys([self.ai_model, *extra]))

    @property
    def ai_base_url(self) -> str | None:
        return self.GEMINI_BASE_URL if self.ai_provider == "gemini" else None

    @property
    def payments_configured(self) -> bool:
        return bool(self.PAYMENT_PROVIDER and self.PAYMENT_PROVIDER_SECRET)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
