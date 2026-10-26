"""Calibra a nota mínima de relevância do RAG (RAG_MIN_RELEVANCE).

Roda a busca vetorial com o provedor de embeddings configurado (EMBEDDING_PROVIDER): com gemini
custa centésimos de centavo; com local, sem rede e sem custo. A base real exige RAG_REAL_AUTORIZADO.

A coleção usa distância L2 ao quadrado e os vetores são normalizados (norma 1), então
    cosseno = 1 - distância / 2
Usamos o cosseno (0-1, maior = mais parecido) por ser estável e fácil de interpretar.

Uso:
    python scripts/calibrar_rag.py            # tabela + melhor limiar
    python scripts/calibrar_rag.py --limiar 0.35   # avalia um limiar específico
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Perguntas DENTRO do domínio (devem recuperar algo) e FORA (devem ser rejeitadas).
PERGUNTAS_DENTRO = [
    "Como solicito férias?",
    "Com quanto tempo de antecedência devo pedir férias?",
    "Como funciona o banco de horas?",
    "Como registro meu ponto?",
    "Como faço o registro de horas trabalhadas?",
    "Quais são as etapas do plano de carreira?",
    "Como funciona a sprint planning?",
    "Qual a duração de uma sprint?",
    "Quais benefícios a empresa oferece?",
    "Como funciona o vale refeição?",
    "Quais os cuidados com o servidor?",
    "Como faço para me ausentar do trabalho?",
    "O que é a política de ausências?",
    "Quais as salas do Discord e para que servem?",
    "Quais são as boas práticas da empresa?",
]
PERGUNTAS_FORA = [
    "Qual a capital da França?",
    "Receita de bolo de chocolate",
    "Qual a cotação do dólar hoje?",
    "Quem ganhou a copa do mundo de 2022?",
    "Como treinar um cachorro para sentar?",
    "Qual a previsão do tempo para amanhã?",
    "Explique a teoria da relatividade",
    "Quem escreveu Dom Casmurro?",
]


def distancia_para_cosseno(distancia_l2_quadrada: float) -> float:
    """Converte a distância L2² do Chroma (vetores unitários) em similaridade de cosseno."""
    return 1.0 - distancia_l2_quadrada / 2.0


def melhor_score(store, pergunta: str, k: int = 3):
    """Devolve (melhor cosseno, fonte do melhor trecho) para a pergunta."""
    resultados = store.similarity_search_with_score(pergunta, k=k)
    if not resultados:
        return 0.0, "-"
    doc, dist = min(resultados, key=lambda r: r[1])
    return distancia_para_cosseno(dist), doc.metadata.get("source", "?")


def avaliar(limiar: float, dentro, fora):
    """Falsos negativos (dentro rejeitada) e falsos positivos (fora aceita)."""
    fn = [p for p, s, _ in dentro if s < limiar]
    fp = [p for p, s, _ in fora if s >= limiar]
    return fn, fp


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limiar", type=float, default=None, help="avalia só este limiar")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--golden", action="store_true",
                    help="usa as perguntas do golden set da base ativa (RAG_BASE) em vez das listas fixas")
    args = ap.parse_args()

    from src.tools.policy_tools import get_policy_store
    store = get_policy_store()

    perguntas_dentro, perguntas_fora = PERGUNTAS_DENTRO, PERGUNTAS_FORA
    if args.golden:
        import json
        from src.config import settings
        with open(settings.rag_paths()["golden"], encoding="utf-8") as fh:
            casos = json.load(fh)["casos"]
        perguntas_dentro = [c["pergunta"] for c in casos if "fonte_esperada" in c]
        perguntas_fora = [c["pergunta"] for c in casos if c.get("esperado") == "recusa"]
        print(f"Golden set da base '{settings.rag_base}': {len(perguntas_dentro)} dentro, {len(perguntas_fora)} fora")

    dentro = [(p, *melhor_score(store, p, args.k)) for p in perguntas_dentro]
    fora = [(p, *melhor_score(store, p, args.k)) for p in perguntas_fora]

    for titulo, linhas in (("DENTRO do domínio", dentro), ("FORA do domínio", fora)):
        print(f"\n== {titulo} ==")
        for p, s, src in sorted(linhas, key=lambda x: -x[1]):
            print(f"  {s:6.3f}  {p:<55} {src}")

    min_dentro = min(s for _, s, _ in dentro)
    max_fora = max(s for _, s, _ in fora)
    print(f"\nMenor score dentro: {min_dentro:.3f} | Maior score fora: {max_fora:.3f}")

    if args.limiar is not None:
        candidatos = [args.limiar]
    else:
        candidatos = [round(x / 100, 2) for x in range(10, 71, 2)]
    print("\nlimiar  falsos_neg  falsos_pos  erros")
    melhor = None
    for lim in candidatos:
        fn, fp = avaliar(lim, dentro, fora)
        erros = len(fn) + len(fp)
        print(f"  {lim:.2f}  {len(fn):10d}  {len(fp):10d}  {erros:5d}")
        # Empate: prefere o limiar mais baixo que minimiza erros, desempatando por menos FN
        # (preferimos responder a recusar uma pergunta legítima).
        chave = (erros, len(fn))
        if melhor is None or chave < melhor[0]:
            melhor = (chave, lim, fn, fp)
    _, lim, fn, fp = melhor
    print(f"\nMelhor limiar (menos erros): {lim:.2f}")
    print("  Falsos negativos:", fn or "nenhum")
    print("  Falsos positivos:", fp or "nenhum")
    if min_dentro > max_fora:
        print(f"  Separação perfeita: ponto médio = {(min_dentro + max_fora) / 2:.3f}")


if __name__ == "__main__":
    main()
