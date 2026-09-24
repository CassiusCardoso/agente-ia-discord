import os
from typing import Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configurações centralizadas da aplicação."""
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Provedor do LLM
    llm_provider: str = Field(default="gemini", description="Provedor: gemini, claude ou openai")
    
    # Chaves de API
    gemini_api_key: Optional[str] = Field(default=None, alias="GEMINI_API_KEY")
    anthropic_api_key: Optional[str] = Field(default=None, alias="ANTHROPIC_API_KEY")
    
    # Parâmetros de Inferência (Conceitos OCI / Oracle)
    default_model: str = Field(default="gemini-3.8-flash", alias="DEFAULT_MODEL")
    default_temperature: float = Field(default=0.2, ge=0.0, le=2.0, alias="DEFAULT_TEMPERATURE")
    max_output_tokens: int = Field(default=2048, ge=1, alias="MAX_OUTPUT_TOKENS")
    
    # Discord
    discord_bot_token: Optional[str] = Field(default=None, alias="DISCORD_BOT_TOKEN")
    
    # Jira (Fase 3)
    jira_url: Optional[str] = Field(default=None, alias="JIRA_URL")
    jira_user_email: Optional[str] = Field(default=None, alias="JIRA_USER_EMAIL")
    jira_api_token: Optional[str] = Field(default=None, alias="JIRA_API_TOKEN")


# Instância global reutilizável
settings = Settings()
