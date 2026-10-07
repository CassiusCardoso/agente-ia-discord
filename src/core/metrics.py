"""Módulo de Telemetria e Coleta de Métricas em Tempo Real da ACME Consultoria.

Conceito-Chave para a Certificação Oracle e Observabilidade em IA Generativa:
- Observabilidade & Telemetria:
  Monitoramento contínuo de latência (p95, média, min, max), consumo de tokens,
  distribuição de tráfego entre provedores LLM (Gemini, Groq, Cerebras, Anthropic) e confiabilidade operacional (Tool Success Rate).
"""

import time
import threading
from typing import Dict, Any, List, Optional

# Provedores sempre exibidos (mesmo com zero requisições)
KNOWN_PROVIDERS = ("gemini", "groq", "cerebras", "anthropic")


class MetricsCollector:
    """
    Coletor central de telemetria e métricas em tempo real do assistente ACME Consultoria.
    Thread-safe e projetado para expor métricas via API REST e dashboards corporativos.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    @staticmethod
    def _empty_provider() -> Dict[str, Any]:
        return {
            "requests": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "total_latency_ms": 0.0,
        }

    def reset(self) -> None:
        """Reinicia todos os contadores e coletores de dados."""
        with self._lock:
            self.total_messages: int = 0
            self.latencies_ms: List[float] = []
            
            # Contagem de tokens global
            self.total_prompt_tokens: int = 0
            self.total_completion_tokens: int = 0
            
            # Métricas por provedor (Groq, Gemini, etc.)
            self.providers: Dict[str, Dict[str, Any]] = {
                name: self._empty_provider() for name in KNOWN_PROVIDERS
            }

            # Métricas de execução de ferramentas (Tools)
            self.total_tool_calls: int = 0
            self.successful_tool_calls: int = 0
            self.failed_tool_calls: int = 0
            self.tools_breakdown: Dict[str, Dict[str, Any]] = {}

            # Eventos de guardrail (Fase 4): ex. output_masked, rate_limited
            self.guardrail_events: Dict[str, int] = {}

    def record_guardrail_event(self, name: str, count: int = 1) -> None:
        """Conta um evento de guardrail (resposta mascarada, usuário limitado...)."""
        with self._lock:
            self.guardrail_events[name] = self.guardrail_events.get(name, 0) + count

    def _normalize_provider(self, provider: Optional[str]) -> str:
        """Normaliza o nome do provedor LLM."""
        if not provider:
            return "unknown"
        p = provider.lower().strip()
        if "groq" in p:
            return "groq"
        if "gemini" in p or "google" in p:
            return "gemini"
        if "cerebras" in p:
            return "cerebras"
        if "claude" in p or "anthropic" in p:
            return "anthropic"
        return p

    def record_message(
        self,
        latency_ms: float,
        provider: Optional[str] = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        success: bool = True,
    ) -> None:
        """Registra a conclusão de uma interação/mensagem com o usuário."""
        with self._lock:
            self.total_messages += 1
            if latency_ms >= 0:
                self.latencies_ms.append(float(latency_ms))
            
            self.total_prompt_tokens += prompt_tokens
            self.total_completion_tokens += completion_tokens

            norm_provider = self._normalize_provider(provider)
            if norm_provider not in self.providers:
                self.providers[norm_provider] = self._empty_provider()

            prov_data = self.providers[norm_provider]
            prov_data["requests"] += 1
            prov_data["prompt_tokens"] += prompt_tokens
            prov_data["completion_tokens"] += completion_tokens
            prov_data["total_tokens"] += (prompt_tokens + completion_tokens)
            prov_data["total_latency_ms"] += max(0.0, float(latency_ms))

    def record_tool_call(
        self,
        tool_name: str,
        success: bool = True,
        latency_ms: float = 0.0,
        error: Optional[str] = None,
    ) -> None:
        """Registra uma execução de ferramenta (Tool / Function Call)."""
        with self._lock:
            self.total_tool_calls += 1
            if success:
                self.successful_tool_calls += 1
            else:
                self.failed_tool_calls += 1

            if tool_name not in self.tools_breakdown:
                self.tools_breakdown[tool_name] = {
                    "total_calls": 0,
                    "successful_calls": 0,
                    "failed_calls": 0,
                    "total_latency_ms": 0.0,
                    "last_error": None,
                }

            tb = self.tools_breakdown[tool_name]
            tb["total_calls"] += 1
            if success:
                tb["successful_calls"] += 1
            else:
                tb["failed_calls"] += 1
                tb["last_error"] = str(error) if error else "Erro desconhecido"
            tb["total_latency_ms"] += max(0.0, float(latency_ms))

    def get_latency_stats(self) -> Dict[str, float]:
        """Calcula estatísticas de tempo de resposta."""
        if not self.latencies_ms:
            return {
                "avg_ms": 0.0,
                "min_ms": 0.0,
                "max_ms": 0.0,
                "p95_ms": 0.0,
                "last_ms": 0.0,
            }

        sorted_lat = sorted(self.latencies_ms)
        n = len(sorted_lat)
        avg_ms = sum(sorted_lat) / n
        min_ms = sorted_lat[0]
        max_ms = sorted_lat[-1]
        p95_idx = int(n * 0.95)
        p95_ms = sorted_lat[min(p95_idx, n - 1)]
        last_ms = self.latencies_ms[-1]

        return {
            "avg_ms": round(avg_ms, 2),
            "min_ms": round(min_ms, 2),
            "max_ms": round(max_ms, 2),
            "p95_ms": round(p95_ms, 2),
            "last_ms": round(last_ms, 2),
        }

    def get_tool_metrics(self) -> Dict[str, Any]:
        """Calcula métricas agregadas de taxa de sucesso e divisão por ferramenta."""
        total = self.total_tool_calls
        success_rate = (
            round((self.successful_tool_calls / total) * 100, 2)
            if total > 0
            else 100.0
        )

        by_tool = {}
        for name, data in self.tools_breakdown.items():
            t_total = data["total_calls"]
            t_rate = (
                round((data["successful_calls"] / t_total) * 100, 2)
                if t_total > 0
                else 100.0
            )
            t_avg_lat = (
                round(data["total_latency_ms"] / t_total, 2)
                if t_total > 0
                else 0.0
            )
            by_tool[name] = {
                "total_calls": t_total,
                "successful_calls": data["successful_calls"],
                "failed_calls": data["failed_calls"],
                "success_rate_percent": t_rate,
                "avg_latency_ms": t_avg_lat,
                "last_error": data["last_error"],
            }

        return {
            "total_calls": self.total_tool_calls,
            "successful_calls": self.successful_tool_calls,
            "failed_calls": self.failed_tool_calls,
            "success_rate_percent": success_rate,
            "by_tool": by_tool,
        }

    def get_provider_breakdown(self) -> Dict[str, Any]:
        """Retorna a divisão detalhada de tráfego e tokens por provedor LLM."""
        res = {}
        for prov, d in self.providers.items():
            reqs = d["requests"]
            avg_lat = (
                round(d["total_latency_ms"] / reqs, 2)
                if reqs > 0
                else 0.0
            )
            res[prov] = {
                "requests": reqs,
                "prompt_tokens": d["prompt_tokens"],
                "completion_tokens": d["completion_tokens"],
                "total_tokens": d["total_tokens"],
                "avg_latency_ms": avg_lat,
            }
        return res

    def get_metrics(self) -> Dict[str, Any]:
        """Retorna o snapshot completo de telemetria em tempo real."""
        with self._lock:
            total_tokens = self.total_prompt_tokens + self.total_completion_tokens
            latency_stats = self.get_latency_stats()
            tools_stats = self.get_tool_metrics()
            providers_stats = self.get_provider_breakdown()

            groq_reqs = providers_stats.get("groq", {}).get("requests", 0)
            gemini_reqs = providers_stats.get("gemini", {}).get("requests", 0)
            total_llm_reqs = sum(p["requests"] for p in providers_stats.values())

            groq_share_pct = (
                round((groq_reqs / total_llm_reqs) * 100, 2)
                if total_llm_reqs > 0
                else 0.0
            )
            gemini_share_pct = (
                round((gemini_reqs / total_llm_reqs) * 100, 2)
                if total_llm_reqs > 0
                else 0.0
            )

            return {
                "total_messages": self.total_messages,
                "tokens": {
                    "prompt_tokens": self.total_prompt_tokens,
                    "completion_tokens": self.total_completion_tokens,
                    "total_tokens": total_tokens,
                },
                "latency": latency_stats,
                "tools": tools_stats,
                "providers": providers_stats,
                "guardrails": dict(self.guardrail_events),
                "provider_distribution": {
                    "groq_requests": groq_reqs,
                    "gemini_requests": gemini_reqs,
                    "groq_share_percent": groq_share_pct,
                    "gemini_share_percent": gemini_share_pct,
                    "cerebras_requests": providers_stats.get("cerebras", {}).get("requests", 0),
                    "anthropic_requests": providers_stats.get("anthropic", {}).get("requests", 0),
                },
            }

    def get_summary(self) -> Dict[str, Any]:
        """Alias para get_metrics() garantindo interoperabilidade."""
        return self.get_metrics()


# Instância global reutilizável
metrics_collector = MetricsCollector()
telemetry_collector = metrics_collector
