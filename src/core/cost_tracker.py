"""Módulo de FinOps e Rastreamento de Custos de Inferência LLM.

Conceito-Chave para a Certificação Oracle:
- Token Budgeting & FinOps:
  Calcular e prever os custos operacionais de modelos de fundação
  com base na contagem de tokens de entrada (Prompt Tokens) e saída (Candidate Tokens).
"""

from typing import Dict, Any, Optional


# Tabela de preços por milhão de tokens (USD)
# Referência: tabelas públicas dos provedores (2026). É estimativa; o valor faturado vem do provedor.
MODEL_PRICING: Dict[str, Dict[str, float]] = {
    "gemini-3.1-flash-lite": {"input_per_million": 0.25, "output_per_million": 1.50},
    "gemini-3.5-flash-lite": {"input_per_million": 0.30, "output_per_million": 2.50},
    "gemini-3.5-flash": {"input_per_million": 1.50, "output_per_million": 9.00},
    "gemini-3.6-flash": {
        "input_per_million": 0.15,
        "output_per_million": 0.60,
    },
    # O mesmo modelo custa diferente por provedor: Groq (com prefixo openai/) x Cerebras
    "openai/gpt-oss-120b": {"input_per_million": 0.15, "output_per_million": 0.60},
    "gpt-oss-120b": {"input_per_million": 0.35, "output_per_million": 0.75},
    "claude-haiku-4-5": {"input_per_million": 1.00, "output_per_million": 5.00},
    "claude-3-5-sonnet-20241022": {
        "input_per_million": 3.00,
        "output_per_million": 15.00,
    },
    "default": {
        "input_per_million": 0.10,
        "output_per_million": 0.40,
    }
}

# Cotação base para conversão em Reais (BRL)
USD_TO_BRL_RATE: float = 5.50


class CostTracker:
    def __init__(self):
        self.total_requests: int = 0
        self.total_prompt_tokens: int = 0
        self.total_candidates_tokens: int = 0
        self.total_cost_usd: float = 0.0

    def track_usage(
        self,
        prompt_tokens: int,
        candidates_tokens: int,
        model_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """Registra o uso de tokens de uma requisição e calcula os custos."""
        model = (model_name or "gemini-3.1-flash-lite").lower().strip()
        pricing = MODEL_PRICING.get(model, MODEL_PRICING["default"])

        # Cálculo do custo da requisição
        cost_input = (prompt_tokens / 1_000_000.0) * pricing["input_per_million"]
        cost_output = (candidates_tokens / 1_000_000.0) * pricing["output_per_million"]
        request_cost_usd = cost_input + cost_output

        # Acúmulo global
        self.total_requests += 1
        self.total_prompt_tokens += prompt_tokens
        self.total_candidates_tokens += candidates_tokens
        self.total_cost_usd += request_cost_usd

        return {
            "prompt_tokens": prompt_tokens,
            "candidates_tokens": candidates_tokens,
            "total_tokens": prompt_tokens + candidates_tokens,
            "request_cost_usd": request_cost_usd,
            "request_cost_brl": request_cost_usd * USD_TO_BRL_RATE,
        }

    def get_summary(self) -> Dict[str, Any]:
        """Retorna o resumo acumulado de consumo e custos."""
        total_tokens = self.total_prompt_tokens + self.total_candidates_tokens
        total_cost_brl = self.total_cost_usd * USD_TO_BRL_RATE
        
        return {
            "total_requests": self.total_requests,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_candidates_tokens": self.total_candidates_tokens,
            "total_tokens": total_tokens,
            "total_cost_usd": self.total_cost_usd,
            "total_cost_brl": total_cost_brl,
        }

    def format_discord_summary(self) -> str:
        """Formata o relatório financeiro para exibição no Discord."""
        summary = self.get_summary()
        return (
            "📊 **Relatório Financeiro & Consumo de Tokens (FinOps)**\n\n"
            f"• **Requisições Processadas:** {summary['total_requests']}\n"
            f"• **Tokens de Entrada (Prompt):** {summary['total_prompt_tokens']:,}\n"
            f"• **Tokens de Saída (Geração):** {summary['total_candidates_tokens']:,}\n"
            f"• **Total de Tokens:** {summary['total_tokens']:,}\n"
            f"• **Custo Acumulado (USD):** `${summary['total_cost_usd']:.5f}`\n"
            f"• **Custo Acumulado (BRL):** `R$ {summary['total_cost_brl']:.4f}`\n\n"
            "*(Custo estimado a partir do modelo que de fato respondeu em cada chamada)*"
        )

    def reset(self):
        """Reinicia os contadores (útil para testes)."""
        self.total_requests = 0
        self.total_prompt_tokens = 0
        self.total_candidates_tokens = 0
        self.total_cost_usd = 0.0


# Instância global reutilizável
cost_tracker = CostTracker()
