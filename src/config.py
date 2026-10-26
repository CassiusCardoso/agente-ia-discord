import os
from typing import List, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Provedores elegíveis à derivação automática da cadeia (anthropic fica de fora de propósito)
AUTO_PROVIDERS = ("gemini", "groq", "cerebras")


class Settings(BaseSettings):
    """Configurações centralizadas da aplicação."""
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Provedor do LLM (groq, gemini, cerebras, claude). Usado para derivar a cadeia quando LLM_CHAIN está vazio.
    llm_provider: str = Field(default="groq", alias="LLM_PROVIDER", description="Provedor: groq, gemini, cerebras, claude")

    # Cadeia ordenada de provedores (1º = primário, demais = fallbacks). Ex.: "gemini,groq,cerebras".
    # Vazio -> derivada do LLM_PROVIDER. "anthropic" só entra se estiver listado AQUI (nunca por derivação).
    llm_chain: str = Field(default="", alias="LLM_CHAIN")
    # Tempo máximo (segundos) de cada chamada ao LLM antes de acionar o fallback
    llm_timeout_s: float = Field(default=30.0, gt=0, alias="LLM_TIMEOUT_S")
    
    # Chaves de API
    groq_api_key: Optional[str] = Field(default=None, alias="GROQ_API_KEY")
    gemini_api_key: Optional[str] = Field(default=None, alias="GEMINI_API_KEY")
    anthropic_api_key: Optional[str] = Field(default=None, alias="ANTHROPIC_API_KEY")
    cerebras_api_key: Optional[str] = Field(default=None, alias="CEREBRAS_API_KEY")
    
    # Parâmetros de Inferência e Modelos
    groq_model: str = Field(default="openai/gpt-oss-120b", alias="GROQ_MODEL")
    cerebras_model: str = Field(default="gpt-oss-120b", alias="CEREBRAS_MODEL")
    anthropic_model: str = Field(default="claude-haiku-4-5", alias="ANTHROPIC_MODEL")
    default_model: str = Field(default="gemini-3.1-flash-lite", alias="DEFAULT_MODEL")
    default_temperature: float = Field(default=0.2, ge=0.0, le=2.0, alias="DEFAULT_TEMPERATURE")
    max_output_tokens: int = Field(default=2048, ge=1, alias="MAX_OUTPUT_TOKENS")
    
    # Resiliência: Fallback automático entre provedores (Multi-Provider Fallback)
    enable_llm_fallbacks: bool = Field(default=True, alias="ENABLE_LLM_FALLBACKS")
    
    # Loop do agente e memória (Fase 2): limites contra execução fugitiva e corte de histórico
    agent_max_model_calls: int = Field(default=4, ge=1, alias="AGENT_MAX_MODEL_CALLS")
    agent_max_tool_calls: int = Field(default=3, ge=1, alias="AGENT_MAX_TOOL_CALLS")
    agent_history_messages: int = Field(default=8, ge=2, alias="AGENT_HISTORY_MESSAGES")
    agent_timeout_s: float = Field(default=60.0, gt=0, alias="AGENT_TIMEOUT_S")
    agent_thread_ttl_h: float = Field(default=12.0, gt=0, alias="AGENT_THREAD_TTL_H")

    # Guardrails (Fase 4): limite de uso por usuário (custo) e filtro de saída
    rate_limit_messages: int = Field(default=10, ge=1, alias="RATE_LIMIT_MESSAGES")
    rate_limit_window_s: float = Field(default=60.0, gt=0, alias="RATE_LIMIT_WINDOW_S")
    output_filter_enabled: bool = Field(default=True, alias="OUTPUT_FILTER_ENABLED")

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

    # --- RAG (Fase 3) ---
    # Top-K: quantos trechos a ferramenta busca no banco vetorial. Com chunking por seção (trechos
    # curtos, ~300-1000 caracteres) 5 trechos custam ~1,5 mil caracteres de contexto e dão folga
    # quando o trecho certo não é o 1º.
    rag_top_k: int = Field(default=5, ge=1, le=10, alias="RAG_TOP_K")
    # Nota mínima de relevância (similaridade de cosseno, 0-1). Abaixo dela o trecho é
    # descartado e a ferramenta responde "nenhum documento relevante". Vazio = padrão da base ativa
    # (rag_paths()["min_relevance"]), calibrado com scripts/calibrar_rag.py (ver
    # docs/arquitetura_llm/fase3_rag.md). Definir RAG_MIN_RELEVANCE força o mesmo valor em qualquer base.
    rag_min_relevance: Optional[float] = Field(default=None, ge=0.0, le=1.0, alias="RAG_MIN_RELEVANCE")

    @field_validator("rag_min_relevance", mode="before")
    @classmethod
    def _min_relevance_vazio(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    # Base de conhecimento do RAG: "demo" (fictícia, padrão) ou "real" (documentos da empresa).
    # Cada uma tem diretório de documentos, diretório Chroma e coleção próprios: nunca se misturam.
    rag_base: str = Field(default="demo", alias="RAG_BASE", description="demo | real")

    @field_validator("rag_base", mode="before")
    @classmethod
    def _normaliza_rag_base(cls, v):
        v = (v or "demo").strip().lower() if isinstance(v, str) else "demo"
        if v not in ("demo", "real"):
            raise ValueError("RAG_BASE deve ser 'demo' ou 'real'")
        return v

    # Provedor de embeddings: "gemini" (API paga, sem treino; padrão, ~150-200 MB de RAM) ou
    # "local" (fastembed/ONNX, sem rede, ~580 MB a mais; testes e uso offline).
    embedding_provider: str = Field(default="gemini", alias="EMBEDDING_PROVIDER", description="gemini | local")

    @field_validator("embedding_provider", mode="before")
    @classmethod
    def _normaliza_embedding_provider(cls, v):
        v = (v or "gemini").strip().lower() if isinstance(v, str) else "gemini"
        if v not in ("gemini", "local"):
            raise ValueError("EMBEDDING_PROVIDER deve ser 'gemini' ou 'local'")
        return v

    # Trava da base real: com embeddings no Gemini, indexar a base real envia TODOS os documentos
    # da empresa para a API. Só com autorização explícita (RH), ver docs/apresentacao_rh/PLANO.md.
    rag_real_autorizado: bool = Field(default=False, alias="RAG_REAL_AUTORIZADO")

    def base_real_bloqueada(self) -> bool:
        """True se a base real não pode ser usada: embeddings externos sem autorização."""
        return self.embedding_provider == "gemini" and not self.rag_real_autorizado

    def rag_paths(self) -> dict:
        """Caminhos da base ativa: documentos, diretório Chroma, coleção e golden set."""
        return self.rag_paths_de(self.rag_base)

    def rag_paths_de(self, base: str) -> dict:
        """Caminhos de uma base específica ("demo" ou "real")."""
        if base == "real":
            return {
                "knowledge_dir": os.path.join("data", "curated_knowledge"),
                "persist_directory": "./chroma_db",
                "collection_name": "company_policies",
                "golden": os.path.join("eval", "golden_set.json"),
                # Por provedor de embeddings (as escalas de cosseno são diferentes). O 0,40 foi
            # calibrado com o modelo local; o do Gemini só pode ser medido após a autorização.
            "min_relevance": {"gemini": 0.40, "local": 0.40},
                "company_name": "ACME Consultoria",
                "scope": (
                    "trabalho remoto/híbrido, férias, benefícios, equipamentos, suporte de TI, "
                    "plano de carreira, metodologia Scrum, código de conduta e reembolsos"
                ),
            }
        return {
            "knowledge_dir": os.path.join("data", "demo_knowledge"),
            "persist_directory": "./chroma_db_demo",
            "collection_name": "company_policies_demo",
            "golden": os.path.join("eval", "golden_set_demo.json"),
            # Gemini: menor nota dentro da base 0,744, maior fora 0,696 (golden set demo) -> ponto médio.
            "min_relevance": {"gemini": 0.72, "local": 0.30},
            "company_name": "Vértice Tecnologia",
            "scope": (
                "ausências e licenças, benefícios e auxílios, código de conduta, férias, "
                "plano de carreira, ponto e banco de horas"
            ),
        }

    def company_name(self) -> str:
        """Nome da empresa dona dos documentos da base ativa."""
        return self.rag_paths()["company_name"]

    def company_scope(self) -> str:
        """Temas cobertos pela base ativa (usado no prompt e na descrição da tool)."""
        return self.rag_paths()["scope"]

    def min_relevance(self) -> float:
        """Nota mínima efetiva: RAG_MIN_RELEVANCE se definida, senão o padrão da base ativa
        para o provedor de embeddings em uso."""
        if self.rag_min_relevance is not None:
            return self.rag_min_relevance
        return self.rag_paths()["min_relevance"][self.embedding_provider]

    @staticmethod
    def _has_key(value: Optional[str]) -> bool:
        """True se a chave existe e não é o placeholder do .env.example."""
        v = (value or "").strip()
        return bool(v) and not (v.startswith("sua_chave") or v.startswith("seu_"))

    def has_provider_key(self, provider: str) -> bool:
        """Informa se há chave utilizável para o provedor (gemini, groq, cerebras, anthropic)."""
        key = {
            "gemini": self.gemini_api_key,
            "groq": self.groq_api_key,
            "cerebras": self.cerebras_api_key,
            "anthropic": self.anthropic_api_key,
        }.get(provider)
        return self._has_key(key)

    def resolved_llm_chain(self) -> List[str]:
        """Nomes dos provedores da cadeia, em ordem de prioridade.

        - LLM_CHAIN preenchido: respeita a ordem (aceita "claude" como apelido de "anthropic").
          Não checa chaves aqui; quem pula provedor sem chave é a fábrica.
        - Vazio: provedor configurado primeiro; depois gemini/groq/cerebras que tiverem chave.
          O anthropic NUNCA entra por derivação (decisão: evitar gasto inesperado).
        """
        def canon(name: str) -> str:
            n = name.strip().lower()
            return "anthropic" if n == "claude" else n

        explicit = [canon(p) for p in (self.llm_chain or "").split(",") if p.strip()]
        if explicit:
            ordered: List[str] = []
            for p in explicit:
                if p not in ordered:
                    ordered.append(p)
            return ordered

        derived: List[str] = []
        first = canon(self.llm_provider or "")
        if first in AUTO_PROVIDERS:
            derived.append(first)
        for p in AUTO_PROVIDERS:
            if p not in derived and self.has_provider_key(p):
                derived.append(p)
        return derived

    def resolved_public_base_url(self) -> Optional[str]:
        """PUBLIC_BASE_URL ou, na falta, `https://` + RAILWAY_PUBLIC_DOMAIN (sem barra final)."""
        if self.public_base_url and self.public_base_url.strip():
            return self.public_base_url.strip().rstrip("/")
        if self.railway_public_domain and self.railway_public_domain.strip():
            return "https://" + self.railway_public_domain.strip().rstrip("/")
        return None


# Instância global reutilizável
settings = Settings()
