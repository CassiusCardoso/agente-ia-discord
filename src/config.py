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
    groq_model: str = Field(default="openai/gpt-oss-120b", alias="GROQ_MODEL")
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
    # Chamados (issues de ajuda entre pessoas, com worklog por sessão)
    jira_chamados_project: Optional[str] = Field(default=None, alias="JIRA_CHAMADOS_PROJECT")
    jira_chamados_issue_type: Optional[str] = Field(default=None, alias="JIRA_CHAMADOS_ISSUE_TYPE")
    jira_chamados_link_type: str = Field(default="Relates", alias="JIRA_CHAMADOS_LINK_TYPE")

    # GitHub Tracker (dashboard ao vivo + /github no Discord)
    github_owner: Optional[str] = Field(default=None, alias="GITHUB_OWNER")
    github_owner_type: str = Field(default="user", alias="GITHUB_OWNER_TYPE", description="user | org")
    github_token: Optional[str] = Field(default=None, alias="GITHUB_TOKEN")
    github_webhook_secret: Optional[str] = Field(default=None, alias="GITHUB_WEBHOOK_SECRET")
    dashboard_signing_key: Optional[str] = Field(default=None, alias="DASHBOARD_SIGNING_KEY")
    public_base_url: Optional[str] = Field(default=None, alias="PUBLIC_BASE_URL")
    railway_public_domain: Optional[str] = Field(default=None, alias="RAILWAY_PUBLIC_DOMAIN")
    github_db_path: str = Field(default="/data/github.db", alias="GITHUB_DB_PATH")
    github_dashboard_ttl_min: int = Field(default=60, ge=1, alias="GITHUB_DASHBOARD_TTL_MIN")
    github_retention_days: int = Field(default=30, ge=1, alias="GITHUB_RETENTION_DAYS")

    def resolved_public_base_url(self) -> Optional[str]:
        """PUBLIC_BASE_URL ou, na falta, `https://` + RAILWAY_PUBLIC_DOMAIN (sem barra final)."""
        if self.public_base_url and self.public_base_url.strip():
            return self.public_base_url.strip().rstrip("/")
        if self.railway_public_domain and self.railway_public_domain.strip():
            return "https://" + self.railway_public_domain.strip().rstrip("/")
        return None


# Instância global reutilizável
settings = Settings()
