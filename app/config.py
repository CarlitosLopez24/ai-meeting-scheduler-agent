from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    app_name: str = "Meeting Scheduler API"
    debug: bool = True
    
    # AI Provider (Groq - free tier)
    groq_api_key: str = ""
    ai_model: str = "llama-3.3-70b-versatile"
    
    # Google Calendar
    google_credentials_path: str = "credentials.json"
    google_token_path: str = "token.json"
    
    # Meeting defaults
    default_meeting_duration_minutes: int = 30
    working_hours_start: int = 8   # 8 AM
    working_hours_end: int = 18    # 6 PM
    timezone: str = "America/Bogota"
    
    model_config = {"env_file": ".env", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
