# Arquitetura LLM do Agente ACME: robustez em 5 fases

Este índice resume a implementação feita a partir dos estudos da certificação Oracle
(Agentic AI). Os estudos descrevem um agente em três componentes: **LLM = cérebro,
tools = mãos, orquestração = loop**. Eles descrevem também **5 camadas de defesa em
profundidade** (Aula 5). Cada fase ataca uma lacuna real encontrada no código e em produção.

| Fase | Branch | Documento | Componente dos estudos |
|---|---|---|---|
| 1 · Cérebro confiável e visível | `claude/llm-fase1-cerebro-v2` | [fase1_cerebro.md](fase1_cerebro.md) | LLM (cérebro) + observabilidade (camada 5) |
| 2 · Loop e memória sob controle | `claude/llm-fase2-loop` | [fase2_loop_memoria.md](fase2_loop_memoria.md) | Orquestração (loop, memória curta, execução fugitiva) |
| 3 · RAG preciso e seguro | `claude/llm-fase3-rag` | [fase3_rag.md](fase3_rag.md) | Tools (mãos), grounding, injeção indireta (camada 2) |
| 4 · Guardrails de saída e de uso | `claude/llm-fase4-guardrails` | [fase4_guardrails.md](fase4_guardrails.md) | Filtro de saída (camada 4), custo/execução fugitiva |
| 5 · Avaliação com dados | `claude/llm-fase5-avaliacao` | [fase5_avaliacao.md](fase5_avaliacao.md) | Escolha de modelo "além do benchmark" (Aula 2) |

Dependências entre branches: 1 → (2, 3, 5); 2 → 4. A branch `claude/llm-integracao` junta
as cinco sem conflitos.

## Antes × depois

| Problema (antes) | Solução (depois) |
|---|---|
| Fallback Gemini → Groq silencioso (3 incidentes em produção) | `LLM_CHAIN` + `max_retries=0` + log `llm.telemetry` por chamada (`llm_ok` / `llm_error` com motivo) |
| Métricas com o provedor *configurado* e tokens só da última chamada | `summarize_turn_usage`: soma todas as chamadas do turno e registra o provedor real |
| Custo com preço errado ou inexistente | `MODEL_PRICING` com os modelos em uso |
| `create_react_agent` obsoleto, sem limite de iterações | `langchain.agents.create_agent` + `ModelCallLimit(4)` / `ToolCallLimit(3)` |
| Histórico inteiro reenviado a cada mensagem; RAM sem limite | Corte destrutivo nas últimas 8 mensagens + expiração de threads após 12 h |
| Discord "digitando" para sempre se o provedor travar | `AGENT_TIMEOUT_S=60`, com mensagem amigável |
| Banco vetorial recarregado a cada consulta | Instância única por processo |
| Sempre 3 trechos, mesmo irrelevantes | Nota mínima calibrada (`RAG_MIN_RELEVANCE=0.50`, cosseno) |
| Trechos podiam ser lidos como instrução | `<documentos_recuperados>` + regra "dado, não instrução" no prompt |
| Resposta sem filtro; erro mostrava `str(e)` ao usuário | `filter_output` (CPF/chaves/senhas) + erro genérico com código de correlação |
| Sem limite por usuário | Janela deslizante: 10 mensagens / 60 s por usuário |
| Escolha de modelo no "achismo" | `eval/golden_set.json` (19 casos) + `scripts/eval_agent.py` |

## Defesa em profundidade (Aula 5) depois das fases

| Camada | O que o projeto tem |
|---|---|
| 1 · Validação de input | Regex anti-injeção, sanitização Unicode, máscara de PII, **rate limit por usuário** (F4) |
| 2 · Guardrails no LLM | System prompt com limites, **conteúdo recuperado delimitado e tratado como dado** (F3), **limites de chamadas** (F2) |
| 3 · Limites de ferramenta | Única tool de leitura (privilégio mínimo), **teto de 3 chamadas de tool** (F2) |
| 4 · Filtro de saída | **`filter_output`** antes do Discord e **erro genérico** (F4) |
| 5 · Observabilidade | **Log por chamada com provedor, modelo, tokens, latência e motivo de fallback** (F1); métricas com o provedor real |

## Principais tradeoffs (detalhes em cada documento)

- **Fallback imediato (`max_retries=0`)**: troca rápido e de forma visível, mas um 429/503 de 1 s
  também vira troca de provedor (F1).
- **Corte de histórico destrutivo por mensagens**: barato e previsível, contém RAM; perde o
  contexto antigo e perguntas de acompanhamento longas (F2). O resumo automático foi descartado
  porque custa uma chamada extra.
- **Limites 4/3**: bloqueiam o loop fugitivo, mas perguntas que exigem muitas buscas recebem
  resposta parcial (F2).
- **Memória e rate limit em RAM**: simples; perdem estado no restart e não servem para várias
  instâncias (F2/F4).
- **Nota mínima 0.50**: privilegia não recusar perguntas legítimas curtas ("ferias"); cerca de
  metade das perguntas fora do domínio ainda chega ao LLM, e o prompt é a segunda barreira (F3).
- **Delimitadores**: reduzem a injeção indireta, mas não a eliminam (F3).
- **Filtro de saída no Discord, não no agente**: o histórico fica intacto; CLI e avaliação não
  passam pelo filtro (F4). Regex é determinística, com falsos positivos conhecidos (ex.:
  "senha: deve ter 8 caracteres").
- **Avaliação por termos com 19 casos**: barata e determinística; variância alta e não mede
  qualidade de redação (F5).

## Achados para o próximo ciclo

1. **Embeddings fracos em português.** O `all-MiniLM-L6-v2` sobrepõe os scores dentro e fora do
   domínio. Nenhum limiar separa os dois grupos, e o `beneficios.md` nem aparece no top-20 da
   própria pergunta. Trocar por um modelo multilíngue local é a melhoria de maior impacto.
2. **Testes alteram o `chroma_db/` versionado.** A suíte deveria usar um índice temporário.
3. **Documentos com contradições** (ex.: duração da sprint: 1 semana × 15 dias).
4. **Sem teto global de custo**; só o limite por usuário e o orçamento no Google Cloud.
5. **Memória persistente** (SQLite/Postgres) se o bot passar a ter várias instâncias.

## Verificação feita

- Suíte na integração: **235 passed, 4 skipped, 1 failed** sem chaves; a falha só ocorre por
  falta de chave. **240 passed** com o `.env` real.
- Ao vivo (Gemini pago):
  - chamada normal com `llm_ok`;
  - chave inválida forçada com `llm_error` e a Groq assumindo;
  - agente completo com 2 chamadas, 1.773 tokens e tool de RAG acionada;
  - pergunta de acompanhamento respondida pela memória, em 1 chamada.
- Avaliação, modo recuperação: hit@3 de 85,7% estrito e 100% com fontes alternativas; MRR 0,786.
- Avaliação, modo agente: **pendente**. Custa cerca de US$ 0,03 e deve ser executada pelo dono:
  `python scripts/eval_agent.py --modo agente --sim`
