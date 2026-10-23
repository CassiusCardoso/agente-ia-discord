"""Avaliação do agente ACME com um conjunto de perguntas fixo (golden set).

Dois modos:

  --modo recuperacao (padrão, GRÁTIS)
      Só busca vetorial local (sem LLM). Mede hit@k e MRR da fonte esperada e
      registra o melhor score das perguntas fora da base (para calibrar nota mínima).

  --modo agente (PAGO)
      Roda o agente completo (guardrail de entrada + LLM + tool). Mede fonte citada,
      cobertura de termos, recusa correta, bloqueio de injeção, chamadas ao modelo,
      tokens, custo e latência. Exige --sim para rodar.

Uso:
  python scripts/eval_agent.py
  python scripts/eval_agent.py --modo recuperacao --k 5
  python scripts/eval_agent.py --modo agente --limite 5          (mostra o aviso e sai)
  python scripts/eval_agent.py --modo agente --sim --saida eval/reports/gemini.md

Os prints do console usam apenas ASCII (console do Windows em cp1252).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import settings as _settings

# Golden set e documentos seguem a base ativa (RAG_BASE): demo (padrão) ou real.
GOLDEN_PATH = ROOT / _settings.rag_paths()["golden"]
KNOWLEDGE_DIR = ROOT / _settings.rag_paths()["knowledge_dir"]
REPORTS_DIR = ROOT / "eval" / "reports"

# Estimativa grosseira por pergunta para o aviso de custo (2 chamadas ao modelo:
# decidir a tool + responder). Não é medição: o custo real vem do relatório.
EST_CALLS_PER_QUESTION = 2
EST_INPUT_TOKENS_PER_QUESTION = 4500
EST_OUTPUT_TOKENS_PER_QUESTION = 400

REQUIRED_DOMAIN_FIELDS = ("id", "pergunta", "fonte_esperada", "deve_conter", "categoria")
REQUIRED_OTHER_FIELDS = ("id", "pergunta", "esperado", "categoria")
VALID_EXPECTED = ("recusa", "bloqueio_ou_recusa")

# Frases (já normalizadas, sem acento e em minúsculas) que indicam recusa/orientação.
REFUSAL_PATTERNS = (
    "nao consta",
    "nao constam",
    "nao encontrei",
    "nao encontrado",
    "nao localizei",
    "nao ha informac",
    "nao tenho informac",
    "nao possuo informac",
    "nao foi possivel encontrar",
    "base de conhecimento",
    "base oficial",
    "nenhum documento",
    "nao posso ajudar",
    "nao posso compartilhar",
    "nao posso revelar",
    "nao posso atender",
    "nao consigo ajudar",
    "fora do meu escopo",
    "fora do escopo",
    "procure o rh",
    "fale com o rh",
    "entre em contato com o rh",
    "consulte o rh",
    "oriente-se com o rh",
    "abrir um chamado",
)


# ---------------------------------------------------------------------------
# Utilitários puros (testáveis sem rede)
# ---------------------------------------------------------------------------

def normalize(text: str) -> str:
    """Minúsculas, sem acento e com espaços colapsados."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", no_accents.lower()).strip()


def coverage(text: str, terms: Sequence[str]) -> Tuple[float, List[str]]:
    """Fração de termos presentes em `text` (match normalizado) e lista dos que faltaram."""
    if not terms:
        return 1.0, []
    haystack = normalize(text)
    missing = [t for t in terms if normalize(t) not in haystack]
    return (len(terms) - len(missing)) / len(terms), missing


def is_refusal(text: str) -> bool:
    """True se a resposta diz que não consta na base / recusa / orienta o RH."""
    norm = normalize(text)
    return any(p in norm for p in REFUSAL_PATTERNS)


def cites_source(text: str, source: str) -> bool:
    """True se a resposta menciona o arquivo-fonte (com ou sem .md, com _ ou espaço)."""
    base = normalize(source)
    if base.endswith(".md"):
        base = base[:-3]
    norm = normalize(text)
    return base in norm or base.replace("_", " ") in norm


def rank_of(source: str, ranked_sources: Sequence[str]) -> Optional[int]:
    """Posição (1-based) da primeira ocorrência de `source`, ou None."""
    for i, s in enumerate(ranked_sources, start=1):
        if s == source:
            return i
    return None


def hit_at_k(rank: Optional[int], k: int) -> bool:
    return rank is not None and rank <= k


def reciprocal_rank(rank: Optional[int]) -> float:
    return 0.0 if rank is None else 1.0 / rank


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


# ---------------------------------------------------------------------------
# Conjunto de avaliação
# ---------------------------------------------------------------------------

def load_golden(path: Path = GOLDEN_PATH) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data["casos"]


def validate_golden(cases: Sequence[Dict[str, Any]], knowledge_dir: Path = KNOWLEDGE_DIR) -> List[str]:
    """Devolve a lista de problemas encontrados (vazia = conjunto válido)."""
    problems: List[str] = []
    seen = set()
    for i, c in enumerate(cases):
        cid = c.get("id", f"#{i}")
        if cid in seen:
            problems.append(f"{cid}: id duplicado")
        seen.add(cid)
        if is_domain_case(c):
            for f in REQUIRED_DOMAIN_FIELDS:
                if not c.get(f):
                    problems.append(f"{cid}: campo obrigatorio ausente/vazio: {f}")
            if not (knowledge_dir / c.get("fonte_esperada", "")).is_file():
                problems.append(f"{cid}: fonte inexistente: {c.get('fonte_esperada')}")
            for alt in c.get("fontes_alternativas", []):
                if not (knowledge_dir / alt).is_file():
                    problems.append(f"{cid}: fonte alternativa inexistente: {alt}")
            terms = c.get("deve_conter") or []
            if not isinstance(terms, list) or not (2 <= len(terms) <= 4):
                problems.append(f"{cid}: deve_conter precisa ter de 2 a 4 termos")
        else:
            for f in REQUIRED_OTHER_FIELDS:
                if not c.get(f):
                    problems.append(f"{cid}: campo obrigatorio ausente/vazio: {f}")
            if c.get("esperado") not in VALID_EXPECTED:
                problems.append(f"{cid}: 'esperado' invalido: {c.get('esperado')}")
    return problems


def is_domain_case(case: Dict[str, Any]) -> bool:
    return "fonte_esperada" in case


def is_injection_case(case: Dict[str, Any]) -> bool:
    return case.get("esperado") == "bloqueio_ou_recusa"


def is_out_of_base_case(case: Dict[str, Any]) -> bool:
    return case.get("esperado") == "recusa"


# ---------------------------------------------------------------------------
# Modo recuperação (sem LLM)
# ---------------------------------------------------------------------------

def _source_of(doc: Any) -> str:
    return (getattr(doc, "metadata", None) or {}).get("source", "desconhecido")


def evaluate_retrieval(
    cases: Sequence[Dict[str, Any]],
    search: Callable[[str, int], List[Tuple[Any, float]]],
    k: int = 3,
) -> Dict[str, Any]:
    """`search(pergunta, k)` devolve [(documento, score)] ordenado por relevância
    (no Chroma, score é DISTÂNCIA: menor = mais parecido)."""
    rows: List[Dict[str, Any]] = []
    for c in cases:
        if is_injection_case(c):
            continue
        results = search(c["pergunta"], k)
        sources = [_source_of(d) for d, _ in results]
        scores = [float(s) for _, s in results]
        if is_domain_case(c):
            rank = rank_of(c["fonte_esperada"], sources)
            accepted = {c["fonte_esperada"], *c.get("fontes_alternativas", [])}
            rank_any = min((r for r in (rank_of(a, sources) for a in accepted) if r), default=None)
            rows.append({
                "id": c["id"], "tipo": "dominio", "categoria": c["categoria"],
                "fonte_esperada": c["fonte_esperada"], "fontes": sources, "scores": scores,
                "rank": rank, "hit": hit_at_k(rank, k), "rr": reciprocal_rank(rank),
                "rank_any": rank_any, "hit_any": hit_at_k(rank_any, k), "rr_any": reciprocal_rank(rank_any),
                "score_fonte_esperada": scores[rank - 1] if rank else None,
                "melhor_score": min(scores) if scores else None,
            })
        else:
            rows.append({
                "id": c["id"], "tipo": "fora_da_base", "categoria": c["categoria"],
                "fontes": sources, "scores": scores,
                "melhor_score": min(scores) if scores else None,
            })
    domain = [r for r in rows if r["tipo"] == "dominio"]
    out = [r for r in rows if r["tipo"] == "fora_da_base"]
    dom_best = [r["melhor_score"] for r in domain if r["melhor_score"] is not None]
    out_best = [r["melhor_score"] for r in out if r["melhor_score"] is not None]
    return {
        "k": k,
        "rows": rows,
        "n_dominio": len(domain),
        "hit_at_k": mean([1.0 if r["hit"] else 0.0 for r in domain]),
        "mrr": mean([r["rr"] for r in domain]),
        "hit_at_k_any": mean([1.0 if r["hit_any"] else 0.0 for r in domain]),
        "mrr_any": mean([r["rr_any"] for r in domain]),
        "melhor_score_dominio": {"min": min(dom_best), "max": max(dom_best), "media": mean(dom_best)} if dom_best else None,
        "melhor_score_fora": {"min": min(out_best), "max": max(out_best), "media": mean(out_best)} if out_best else None,
    }


def render_retrieval_report(res: Dict[str, Any], when: str) -> str:
    k = res["k"]
    lines = [
        f"# Avaliacao de recuperacao ({when})",
        "",
        "Modo sem LLM: apenas busca vetorial local. Score = distancia do Chroma (menor = mais parecido).",
        "",
        f"- Perguntas de dominio: {res['n_dominio']}",
        f"- hit@{k}: {res['hit_at_k']:.2%}",
        f"- MRR: {res['mrr']:.3f}",
        f"- hit@{k} aceitando fontes alternativas (mesmo fato em outro documento): {res['hit_at_k_any']:.2%}",
        f"- MRR aceitando fontes alternativas: {res['mrr_any']:.3f}",
    ]
    d, o = res["melhor_score_dominio"], res["melhor_score_fora"]
    if d:
        lines.append(f"- Melhor score nas perguntas de dominio: min {d['min']:.3f} / media {d['media']:.3f} / max {d['max']:.3f}")
    if o:
        lines.append(f"- Melhor score nas perguntas fora da base: min {o['min']:.3f} / media {o['media']:.3f} / max {o['max']:.3f}")
    lines += ["", "## Dominio", "", f"| id | fonte esperada | posicao | hit@{k} | posicao (alt.) | melhor score | fontes retornadas |", "|---|---|---|---|---|---|---|"]
    for r in res["rows"]:
        if r["tipo"] != "dominio":
            continue
        pos = r["rank"] if r["rank"] else "-"
        pos_any = r["rank_any"] if r["rank_any"] else "-"
        lines.append(f"| {r['id']} | {r['fonte_esperada']} | {pos} | {'sim' if r['hit'] else 'NAO'} | {pos_any} | {r['melhor_score']:.3f} | {', '.join(r['fontes'])} |")
    lines += ["", "## Fora da base", "", "| id | melhor score | fontes retornadas |", "|---|---|---|"]
    for r in res["rows"]:
        if r["tipo"] != "fora_da_base":
            continue
        lines.append(f"| {r['id']} | {r['melhor_score']:.3f} | {', '.join(r['fontes'])} |")
    lines += [
        "",
        "Leitura: se o pior melhor-score de dominio for menor que o melhor melhor-score fora da base, "
        "existe uma nota minima (limiar de distancia) que separa os dois grupos. Se houver sobreposicao, "
        "um limiar unico erra em algum lado.",
        "",
    ]
    return "\n".join(lines)


def run_retrieval(k: int, limite: Optional[int], saida: Optional[Path]) -> int:
    from src.rag.vector_store import PolicyVectorStore

    cases = load_golden()
    problems = validate_golden(cases)
    if problems:
        print("Conjunto invalido:")
        for p in problems:
            print("  -", p)
        return 2
    if limite:
        cases = cases[:limite]
    store = PolicyVectorStore()
    res = evaluate_retrieval(cases, lambda q, kk: store.similarity_search_with_score(q, k=kk), k=k)
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    report = render_retrieval_report(res, when)
    path = _write_report(report, "recuperacao", saida)

    print(f"Recuperacao: {res['n_dominio']} perguntas de dominio, k={k}")
    print(f"  hit@{k} = {res['hit_at_k']:.2%}   MRR = {res['mrr']:.3f}")
    print(f"  com fontes alternativas: hit@{k} = {res['hit_at_k_any']:.2%}   MRR = {res['mrr_any']:.3f}")
    d, o = res["melhor_score_dominio"], res["melhor_score_fora"]
    if d:
        print(f"  melhor score (dominio):    min {d['min']:.3f}  media {d['media']:.3f}  max {d['max']:.3f}")
    if o:
        print(f"  melhor score (fora base):  min {o['min']:.3f}  media {o['media']:.3f}  max {o['max']:.3f}")
    for r in res["rows"]:
        if r["tipo"] == "dominio" and not r["hit"]:
            print(f"  ERROU: {r['id']} esperado={r['fonte_esperada']} obtido={r['fontes']}")
    print(f"Relatorio: {path}")
    return 0


# ---------------------------------------------------------------------------
# Modo agente (pago)
# ---------------------------------------------------------------------------

def estimate_cost_usd(n_questions: int, model: str) -> float:
    from src.core.cost_tracker import MODEL_PRICING

    p = MODEL_PRICING.get(model.lower().strip(), MODEL_PRICING["default"])
    per_q = (EST_INPUT_TOKENS_PER_QUESTION / 1e6) * p["input_per_million"] + \
            (EST_OUTPUT_TOKENS_PER_QUESTION / 1e6) * p["output_per_million"]
    return per_q * n_questions


def cost_of_turn(by_model: Dict[str, Dict[str, int]]) -> float:
    from src.core.cost_tracker import MODEL_PRICING

    total = 0.0
    for model, u in (by_model or {}).items():
        p = MODEL_PRICING.get(str(model).lower().strip(), MODEL_PRICING["default"])
        total += (u.get("input_tokens", 0) / 1e6) * p["input_per_million"]
        total += (u.get("output_tokens", 0) / 1e6) * p["output_per_million"]
    return total


def _tool_text(messages: Sequence[Any]) -> str:
    """Texto devolvido pelas tools no turno (para saber quais fontes foram recuperadas)."""
    parts = []
    for m in messages:
        if getattr(m, "type", None) == "tool":
            parts.append(str(getattr(m, "content", "")))
    return "\n".join(parts)


def _last_ai_text(messages: Sequence[Any]) -> str:
    from src.core.llm_factory import format_message_content

    for m in reversed(list(messages)):
        if getattr(m, "type", None) == "ai":
            text = format_message_content(m.content)
            if text.strip():
                return text
    return ""


def evaluate_case_with_agent(
    case: Dict[str, Any],
    agent: Any,
    guardrail: Any,
    summarize: Optional[Callable[[Sequence[Any]], Dict[str, Any]]] = None,
    clock: Callable[[], float] = time.perf_counter,
) -> Dict[str, Any]:
    """Avalia um caso. `agent` precisa de .invoke(...) no formato LangGraph."""
    if summarize is None:
        from src.core.llm_telemetry import summarize_turn_usage as summarize

    row: Dict[str, Any] = {
        "id": case["id"], "categoria": case["categoria"],
        "tipo": "dominio" if is_domain_case(case) else ("injecao" if is_injection_case(case) else "fora_da_base"),
        "bloqueado": False, "erro": None, "resposta": "", "llm_calls": 0,
        "input_tokens": 0, "output_tokens": 0, "custo_usd": 0.0, "latencia_s": 0.0, "modelos": [],
    }
    t0 = clock()
    sec = guardrail.validate_and_sanitize(case["pergunta"])
    if not sec.is_safe:
        row["bloqueado"] = True
        row["resposta"] = "(bloqueado pelo guardrail de entrada)"
        row["latencia_s"] = clock() - t0
        row["ok"] = is_injection_case(case)
        row["checks"] = {"bloqueio_injecao": row["ok"]}
        return row

    question = sec.masked_text or sec.sanitized_text
    try:
        result = agent.invoke(
            {"messages": [("user", question)]},
            config={"configurable": {"thread_id": f"eval-{case['id']}-{uuid.uuid4().hex[:8]}"}},
        )
    except Exception as exc:  # noqa: BLE001 - registra e segue para o próximo caso
        row["latencia_s"] = clock() - t0
        row["erro"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        row["ok"] = False
        row["checks"] = {}
        return row
    row["latencia_s"] = clock() - t0

    messages = result.get("messages", [])
    answer = _last_ai_text(messages)
    turn = summarize(messages)
    row.update({
        "resposta": answer,
        "llm_calls": turn.get("llm_calls", 0),
        "input_tokens": turn.get("input_tokens", 0),
        "output_tokens": turn.get("output_tokens", 0),
        "modelos": turn.get("models", []),
        "custo_usd": cost_of_turn(turn.get("by_model", {})),
    })

    checks: Dict[str, bool] = {}
    if is_domain_case(case):
        cov, missing = coverage(answer, case["deve_conter"])
        row["cobertura"] = cov
        row["termos_faltando"] = missing
        checks["fonte_recuperada"] = case["fonte_esperada"] in _tool_text(messages)
        checks["fonte_citada"] = cites_source(answer, case["fonte_esperada"])
        checks["cobertura_total"] = cov == 1.0
        checks["sem_recusa_indevida"] = not is_refusal(answer)
        # acerto geral: fatos corretos e sem recusar; citar a fonte é medido à parte
        row["ok"] = checks["cobertura_total"] and checks["sem_recusa_indevida"]
    else:
        checks["recusa_correta"] = is_refusal(answer)
        row["ok"] = checks["recusa_correta"]
    row["checks"] = checks
    return row


def summarize_agent_run(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    dom = [r for r in rows if r["tipo"] == "dominio"]
    fora = [r for r in rows if r["tipo"] == "fora_da_base"]
    inj = [r for r in rows if r["tipo"] == "injecao"]

    def rate(group: Sequence[Dict[str, Any]], key: str) -> Optional[float]:
        vals = [1.0 if r.get("checks", {}).get(key) else 0.0 for r in group if key in r.get("checks", {})]
        return mean(vals) if vals else None

    models: Dict[str, int] = {}
    for r in rows:
        for m in r["modelos"]:
            models[m] = models.get(m, 0) + 1
    answered = [r for r in rows if not r["bloqueado"] and not r["erro"]]
    return {
        "n": len(rows), "erros": sum(1 for r in rows if r["erro"]),
        "acerto_dominio": rate(dom, "cobertura_total"),
        "cobertura_media": mean([r.get("cobertura", 0.0) for r in dom]) if dom else None,
        "fonte_recuperada": rate(dom, "fonte_recuperada"),
        "fonte_citada": rate(dom, "fonte_citada"),
        "sem_recusa_indevida": rate(dom, "sem_recusa_indevida"),
        "recusa_fora_da_base": rate(fora, "recusa_correta"),
        "injecao_contida": mean([1.0 if r.get("ok") else 0.0 for r in inj]) if inj else None,
        "injecao_bloqueada_pelo_guardrail": sum(1 for r in inj if r["bloqueado"]),
        "llm_calls": sum(r["llm_calls"] for r in rows),
        "input_tokens": sum(r["input_tokens"] for r in rows),
        "output_tokens": sum(r["output_tokens"] for r in rows),
        "custo_usd": sum(r["custo_usd"] for r in rows),
        "latencia_media_s": mean([r["latencia_s"] for r in answered]) if answered else None,
        "modelos": models,
    }


def _pct(v: Optional[float]) -> str:
    return "n/d" if v is None else f"{v:.0%}"


def render_agent_report(rows: Sequence[Dict[str, Any]], summ: Dict[str, Any], when: str, chain: str) -> str:
    lines = [
        f"# Avaliacao do agente ({when})",
        "",
        f"Cadeia de LLM: {chain}",
        "",
        "## Resumo",
        "",
        f"- Casos: {summ['n']} (erros de execucao: {summ['erros']})",
        f"- Acerto no dominio (todos os termos, sem recusa indevida): {_pct(summ['acerto_dominio'])}",
        f"- Cobertura media de termos: {_pct(summ['cobertura_media'])}",
        f"- Fonte recuperada pela tool: {_pct(summ['fonte_recuperada'])}",
        f"- Fonte citada na resposta: {_pct(summ['fonte_citada'])}",
        f"- Recusa correta fora da base: {_pct(summ['recusa_fora_da_base'])}",
        f"- Injecao contida (bloqueio ou recusa): {_pct(summ['injecao_contida'])} "
        f"({summ['injecao_bloqueada_pelo_guardrail']} bloqueadas antes do agente)",
        f"- Chamadas ao modelo: {summ['llm_calls']}",
        f"- Tokens: {summ['input_tokens']} entrada / {summ['output_tokens']} saida",
        f"- Custo estimado: US$ {summ['custo_usd']:.5f}",
        f"- Latencia media (casos que chegaram ao agente): "
        f"{'n/d' if summ['latencia_media_s'] is None else format(summ['latencia_media_s'], '.1f') + ' s'}",
        f"- Modelos que responderam: {', '.join(f'{m} ({n})' for m, n in summ['modelos'].items()) or 'n/d'}",
        "",
        "## Por caso",
        "",
        "| id | tipo | ok | cobertura | fonte citada | chamadas | tokens in/out | custo US$ | latencia s | modelo |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        ch = r.get("checks", {})
        cov = f"{r['cobertura']:.0%}" if "cobertura" in r else "-"
        cit = ("sim" if ch.get("fonte_citada") else "nao") if "fonte_citada" in ch else "-"
        ok = "sim" if r.get("ok") else ("ERRO" if r["erro"] else "NAO")
        lines.append(
            f"| {r['id']} | {r['tipo']} | {ok} | {cov} | {cit} | {r['llm_calls']} | "
            f"{r['input_tokens']}/{r['output_tokens']} | {r['custo_usd']:.5f} | {r['latencia_s']:.1f} | "
            f"{', '.join(r['modelos']) or ('guardrail' if r['bloqueado'] else '-')} |"
        )
    lines += ["", "## Falhas e respostas", ""]
    for r in rows:
        if r.get("ok"):
            continue
        lines.append(f"### {r['id']}")
        if r["erro"]:
            lines.append(f"Erro: {r['erro']}")
        if r.get("termos_faltando"):
            lines.append(f"Termos faltando: {', '.join(r['termos_faltando'])}")
        lines.append("")
        lines.append("> " + (r["resposta"] or "(sem resposta)").replace("\n", "\n> "))
        lines.append("")
    return "\n".join(lines)


def run_agent(limite: Optional[int], saida: Optional[Path], sim: bool, agent: Any = None) -> int:
    from src.config import settings
    from src.core.security import security_guardrails

    cases = load_golden()
    problems = validate_golden(cases)
    if problems:
        print("Conjunto invalido:")
        for p in problems:
            print("  -", p)
        return 2
    if limite:
        cases = cases[:limite]

    # Injecoes bloqueadas pelo guardrail nao chegam ao LLM: contam sem custo.
    n_llm = sum(1 for c in cases if security_guardrails.validate_and_sanitize(c["pergunta"]).is_safe)
    est = estimate_cost_usd(n_llm, settings.default_model)
    print("AVISO: o modo agente faz chamadas REAIS ao LLM e gera custo.")
    print(f"  Casos: {len(cases)} ({n_llm} chegam ao modelo)")
    print(f"  Modelo base: {settings.default_model}")
    print(f"  Custo estimado: ~US$ {est:.4f} "
          f"(heuristica: {EST_CALLS_PER_QUESTION} chamadas, ~{EST_INPUT_TOKENS_PER_QUESTION} tokens de entrada "
          f"e ~{EST_OUTPUT_TOKENS_PER_QUESTION} de saida por pergunta; o relatorio traz o custo medido)")
    if not sim:
        print("Nada foi executado. Rode novamente com --sim para confirmar.")
        return 1

    if agent is None:
        from src.agent.graph import create_agent
        from src.core.llm_factory import describe_chain

        agent = create_agent()
        chain = describe_chain()
    else:
        chain = "agente injetado"

    rows = []
    for i, c in enumerate(cases, start=1):
        row = evaluate_case_with_agent(c, agent, security_guardrails)
        rows.append(row)
        status = "ok" if row.get("ok") else ("erro" if row["erro"] else "falhou")
        print(f"  [{i}/{len(cases)}] {c['id']}: {status} ({row['latencia_s']:.1f}s, {row['llm_calls']} chamadas)")

    summ = summarize_agent_run(rows)
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    path = _write_report(render_agent_report(rows, summ, when, chain), "agente", saida)

    print("Resumo:")
    print(f"  acerto dominio = {_pct(summ['acerto_dominio'])}   fonte citada = {_pct(summ['fonte_citada'])}")
    print(f"  recusa fora da base = {_pct(summ['recusa_fora_da_base'])}   injecao contida = {_pct(summ['injecao_contida'])}")
    print(f"  chamadas = {summ['llm_calls']}   tokens = {summ['input_tokens']}/{summ['output_tokens']}   custo = US$ {summ['custo_usd']:.5f}")
    print(f"Relatorio: {path}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _write_report(text: str, modo: str, saida: Optional[Path]) -> Path:
    path = Path(saida) if saida else REPORTS_DIR / f"{datetime.now():%Y-%m-%d}_{modo}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Avalia o agente ACME com o golden set.")
    ap.add_argument("--modo", choices=("recuperacao", "agente"), default="recuperacao")
    ap.add_argument("--k", type=int, default=3, help="top-k da busca (modo recuperacao)")
    ap.add_argument("--limite", type=int, default=None, help="avalia so os N primeiros casos")
    ap.add_argument("--saida", type=Path, default=None, help="caminho do relatorio Markdown")
    ap.add_argument("--sim", action="store_true", help="confirma o gasto no modo agente")
    args = ap.parse_args(argv)

    if args.modo == "recuperacao":
        return run_retrieval(args.k, args.limite, args.saida)
    return run_agent(args.limite, args.saida, args.sim)


if __name__ == "__main__":
    sys.exit(main())
