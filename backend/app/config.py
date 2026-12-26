from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    openai_api_key: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    whisper_model: str = "base"
    spacy_model: str = "en_core_web_sm"
    sarvam_api_key: str = ""
    transcription_provider: str = "whisper"
    sarvam_model: str = "saaras:v4"
    sarvam_mode: str = "translate"
    sarvam_fallback_to_whisper: bool = True
    sarvam_poll_interval: int = 2
    sarvam_timeout_seconds: int = 120
    database_url: str = ""

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()
