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

    # Provedor do LLM (groq, gemini, claude)
    llm_provider: str = Field(default="groq", alias="LLM_PROVIDER", description="Provedor: groq, gemini, claude")
    
    # Chaves de API
    groq_api_key: Optional[str] = Field(default=None, alias="GROQ_API_KEY")
    gemini_api_key: Optional[str] = Field(default=None, alias="GEMINI_API_KEY")
    anthropic_api_key: Optional[str] = Field(default=None, alias="ANTHROPIC_API_KEY")
    
    # Parâmetros de Inferência e Modelos
    groq_model: str = Field(default="llama-3.3-70b-versatile", alias="GROQ_MODEL")
    default_model: str = Field(default="gemini-3.5-flash", alias="DEFAULT_MODEL")
    default_temperature: float = Field(default=0.2, ge=0.0, le=2.0, alias="DEFAULT_TEMPERATURE")
    max_output_tokens: int = Field(default=2048, ge=1, alias="MAX_OUTPUT_TOKENS")
    
    # Resiliência: Fallback automático entre provedores (Multi-Provider Fallback)
    enable_llm_fallbacks: bool = Field(default=True, alias="ENABLE_LLM_FALLBACKS")
    
    # Discord
    discord_bot_token: Optional[str] = Field(default=None, alias="DISCORD_BOT_TOKEN")
    
    # Jira (Fase 3)
    jira_url: Optional[str] = Field(default=None, alias="JIRA_URL")
    jira_user_email: Optional[str] = Field(default=None, alias="JIRA_USER_EMAIL")
    jira_api_token: Optional[str] = Field(default=None, alias="JIRA_API_TOKEN")


# Instância global reutilizável
settings = Settings()
