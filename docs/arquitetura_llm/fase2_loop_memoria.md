# Fase 2 · Loop e memória sob controle

Parte do plano de robustez da arquitetura LLM do agente ACME. A Fase 1 tratou do **cérebro** (LLM). Esta fase trata da **orquestração**: o loop que liga cérebro e ferramentas, e a memória curta que ele carrega.

## 1. Objetivo e problema

Nos estudos, o agente tem três componentes: LLM = cérebro, tools = mãos, **orquestração = loop**. A orquestração é o "sistema operacional do agente": gerencia o loop, a memória curta (o histórico) e a máquina de estado. Se ela não tem freios, os problemas aparecem na conta e na RAM:

1. **Execução fugitiva** (Aula 5, ameaça 5). O `create_react_agent` não tinha teto explícito (o padrão do LangGraph é 25 passos). Cada volta do loop é uma chamada paga ao LLM. Um modelo que insiste em chamar a tool gasta sem parar.
2. **Histórico que só cresce** ("Agente LangChain por debaixo dos panos"). A cada volta, e a cada mensagem da thread, o histórico inteiro é reenviado ao modelo. Custo e latência crescem com a conversa.
3. **Memória sem expiração.** O `MemorySaver` guarda todas as threads na RAM para sempre. Num bot que roda por dias, a memória só sobe.
4. **"Digitando..." eterno.** Se o provedor travar, nada limitava o tempo total da pergunta e o Discord ficava digitando indefinidamente.
5. `langgraph.prebuilt.create_react_agent` está obsoleto e `with_fallbacks` escondia a troca de provedor dentro do modelo.

## 2. O que mudou

| Arquivo | Mudança |
|---|---|
| `src/agent/graph.py` | Migra para `langchain.agents.create_agent` (importado com alias `_lc_create_agent`, já que o módulo exporta uma função de mesmo nome). `create_agent(checkpointer=None)` mantém a assinatura. Novas funções: `build_agent(chain, ...)` (testável com modelos falsos), `build_middleware(chain)`, `compute_history_cut`, `make_history_trimmer`, classe `FriendlyModelCallLimit`. |
| `src/agent/memory.py` (novo) | `ThreadExpiry`: registra o último uso de cada `thread_id` e apaga do checkpointer as inativas há mais de `AGENT_THREAD_TTL_H`. |
| `src/agent/runtime.py` (novo) | `invoke_with_timeout()` (`asyncio.wait_for` em volta de `ainvoke`) e `AgentTimeoutError`. |
| `src/bot/discord_client.py` | Só o trecho da invocação: checkpointer explícito (`InMemorySaver`), `ThreadExpiry`, `invoke_with_timeout`, e um `except AgentTimeoutError` com mensagem amigável e métrica de falha. |
| `src/config.py`, `.env.example` | `AGENT_MAX_MODEL_CALLS`, `AGENT_MAX_TOOL_CALLS`, `AGENT_HISTORY_MESSAGES`, `AGENT_TIMEOUT_S`, `AGENT_THREAD_TTL_H`. |
| `src/agent/cli.py` | O nó do modelo no `create_agent` chama-se `"model"` (antes `"agent"`); o streaming da CLI foi ajustado. |
| `tests/test_agent_reasoning.py` | Comentário no teste da tool; a estrutura `agent.nodes["tools"].bound.tools_by_name` continua válida no `create_agent`. |
| `tests/test_agent_loop.py` (novo) | 15 testes sem rede (ver seção 6). |

### A pilha de middlewares (ordem)

1. `HistoryTrimmer` (`before_model` próprio): corte de histórico.
2. `ModelFallbackMiddleware(*chain[1:])`, só se houver fallbacks **e** `ENABLE_LLM_FALLBACKS`. Substitui o `with_fallbacks`. A telemetria da Fase 1 (callback em cada modelo) continua enxergando cada tentativa.
3. `FriendlyModelCallLimit(run_limit=AGENT_MAX_MODEL_CALLS, exit_behavior="end")`.
4. `ToolCallLimitMiddleware(run_limit=AGENT_MAX_TOOL_CALLS, exit_behavior="continue")`.

### `exit_behavior` escolhido (e por quê)

O critério: o usuário deve receber **uma resposta**, não uma exceção.

- **Limite de chamadas de modelo: `"end"`.** O grafo termina e injeta uma AIMessage. A biblioteca usa um texto técnico em inglês (`Model call limits exceeded: run limit (4/4)`), que iria direto para o embed. Por isso `FriendlyModelCallLimit` troca por uma mensagem em português ("Não consegui concluir a resposta dentro do limite de consultas por pergunta. Tente reformular..."). A alternativa `"error"` levantaria exceção e cairia no embed de erro operacional.
- **Limite de chamadas de tool: `"continue"`.** A tool excedida devolve um ToolMessage de erro ("Do not make additional tool calls") e o **modelo segue**, respondendo com o que já coletou: normalmente é a melhor resposta possível. Se ele insistir em chamar tools, o limite de modelo encerra o loop. As opções `"end"` e `"error"` descartariam as buscas já pagas.

Com os padrões (4 modelo, 3 tool), o caso normal usa 2 chamadas de modelo e 1 tool. Sobra margem para 1 ou 2 buscas extras.

### Corte de histórico (`AGENT_HISTORY_MESSAGES`, padrão 8)

Decisão do dono do projeto: **corte simples**, não resumo. Regras de `compute_history_cut`:

- Mantém as últimas N mensagens, no máximo.
- A janela **começa numa HumanMessage** sempre que possível. Como um turno é `Human, AI(tool_calls), Tool, ..., AI(final)`, começar numa Human garante que nunca há ToolMessage órfão nem um `AIMessage(tool_calls)` separado dos seus ToolMessages (os pares ficam inteiros dentro do mesmo turno).
- Se a mensagem na posição de corte não é Human, o início **avança** até a próxima Human (a janela fica menor que N). Se não houver Human à frente, **recua** até a Human do turno atual. O turno em andamento nunca é cortado, mesmo que ele sozinho tenha mais que N mensagens.
- Caso anômalo sem nenhuma Human: recua para fora de ToolMessages.

O corte é **destrutivo**: o `before_model` devolve `RemoveMessage` para as mensagens antigas, que somem do estado do checkpointer. Isso limita também a RAM. `summarize_turn_usage` (Fase 1) continua correto: ele soma as AIMessages depois da última HumanMessage, e o corte sempre preserva a Human do turno atual.

### Expiração de threads

O `InMemorySaver` (alias de `MemorySaver`) do langgraph 1.2 tem `delete_thread(thread_id)`. O `ThreadExpiry` guarda o último uso (`touch`) a cada mensagem e chama `maybe_sweep()` na mesma hora, que varre no máximo 1 vez a cada 10 minutos e apaga o que está inativo há mais que o TTL. A lógica fica em `memory.py`, com relógio injetável, longe do handler.

### Timeout

`invoke_with_timeout` envolve todo o `ainvoke` (todas as voltas do loop). No estouro, o bot registra `record_message(success=False)`, manda um embed amigável ("Demorei demais...") sem texto cru do erro, e **apaga a thread** (`forget`). Motivo: o cancelamento pode ocorrer entre uma AIMessage com `tool_calls` já salva e o seu ToolMessage; na mensagem seguinte o provedor rejeitaria esse histórico. Apagar a thread é a recuperação mais simples e segura.

## 3. Configuração (`.env`)

```env
AGENT_MAX_MODEL_CALLS=4      # chamadas ao LLM por pergunta
AGENT_MAX_TOOL_CALLS=3       # buscas na base por pergunta
AGENT_HISTORY_MESSAGES=8     # mensagens mantidas por conversa
AGENT_TIMEOUT_S=60           # prazo da pergunta inteira
AGENT_THREAD_TTL_H=12        # horas de inatividade até apagar a memória da thread
```

## 4. Tradeoffs

- **Limites baixos podem cortar perguntas legítimas.** Uma pergunta composta que exija 4 buscas distintas bate no teto de 3 tools e recebe uma resposta parcial (a tool excedida devolve erro e o modelo responde com o que tem). Aceito: o teto existe para impedir o loop fugitivo, e perguntas compostas podem ser divididas. Se isso aparecer nos logs, suba `AGENT_MAX_TOOL_CALLS` e `AGENT_MAX_MODEL_CALLS` juntos (modelo = tools + 1, no mínimo).
- **Corte destrutivo vs. não destrutivo.** O destrutivo (`before_model` + `RemoveMessage`) reduz tokens **e** RAM, mas o contexto antigo é perdido de vez. O não destrutivo (`wrap_model_call`) só encurta a requisição e preserva o estado: seria mais seguro para auditoria, porém a RAM continuaria crescendo e o checkpoint ficaria cheio. Escolhido o destrutivo, em linha com o objetivo de conter a RAM.
- **Corte por mensagens vs. por tokens vs. resumo.** Contar mensagens é simples, previsível e sem custo extra. Contar tokens é mais preciso (mensagens longas pesam mais, e o resultado da tool com 3 trechos é grande), mas exige um contador por provedor. Resumo (`SummarizationMiddleware`) preserva o sentido, mas gasta **uma chamada de LLM a mais**, adiciona latência e pode alucinar no resumo. Para um bot de FAQ corporativo, em que cada pergunta costuma ser independente, o corte simples dá a melhor relação custo/benefício. A perda: perguntas de acompanhamento ("e para estagiários?") só funcionam se o contexto estiver nas últimas N mensagens.
- **Janela que encolhe.** Para nunca começar fora de uma HumanMessage, a janela pode ter menos que N mensagens (ex.: 6 de 8). É o preço de nunca quebrar um par tool_call/ToolMessage.
- **Memória em RAM vs. persistente.** O `InMemorySaver` perde tudo num restart/deploy (o usuário perde o contexto da conversa) e não funciona com mais de uma instância do bot. Um checkpointer persistente (SQLite/Postgres) resolveria, mas adiciona dependência e estado a operar; fora do escopo agora.
- **TTL de 12 h.** Conversas ociosas por mais que isso são esquecidas. Um TTL menor economiza RAM; um maior preserva o contexto de quem volta no dia seguinte. Como o corte já limita cada thread a poucas mensagens, a RAM por thread é pequena e 12 h é conservador.
- **Timeout fixo vs. timeout por chamada (Fase 1).** `LLM_TIMEOUT_S` (30 s) protege **cada chamada** e aciona o fallback. `AGENT_TIMEOUT_S` (60 s) protege a **pergunta inteira**. O de cada chamada não basta: 4 chamadas de 29 s somariam quase 2 minutos. O de 60 s é fixo: uma pergunta legítima com fallback (30 s perdidos no primário + volta da tool + resposta) pode chegar perto do teto. Mantenha `AGENT_TIMEOUT_S` ≥ `LLM_TIMEOUT_S` + margem para uma segunda chamada.
- **Timeout apaga a thread.** Simples e seguro, mas o usuário perde o contexto daquela conversa quando o agente estoura o prazo.
- **Fallback por middleware vs. `with_fallbacks`.** O middleware é parte do grafo do agente e fica visível na pilha. Como a Fase 1 anexou a telemetria a cada modelo, cada tentativa e cada motivo de falha continuam no log.

## 5. Limitações

- O tempo cancelado pelo `wait_for` interrompe a corrotina, mas uma chamada HTTP já em andamento no provedor pode ser cobrada.
- Os contadores de limite valem **por execução** (`run_limit`). Não há limite por thread ou por usuário (rate limit é da Fase 4).
- O TTL só conhece threads usadas desde o último boot; como o checkpointer também é volátil, isso é equivalente.
- O `ThreadExpiry` não é thread-safe de forma explícita; o bot roda em um único event loop e as operações são síncronas e curtas.
- A mensagem de erro operacional genérica (`except Exception`) ainda mostra `str(e)`; isso é tratado na Fase 4.

## 6. Como testar

Sem rede e sem chaves:

```
venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_agent_loop.py tests/test_agent_reasoning.py tests/test_llm_chain.py
```

`tests/test_agent_loop.py` cobre: fallback via middleware (primário lança erro, secundário responde); pilha sem `ModelFallbackMiddleware` quando desligado ou sem fallbacks; loop infinito de tool calls encerrado com resposta (sem exceção) e teto de chamadas respeitado; `compute_history_cut` (cabe, começa em Human, preserva pares, candidato em ToolMessage, turno atual maior que a janela); corte destrutivo no estado após vários turnos com `summarize_turn_usage` correto; expiração removendo só threads inativas, respeito ao intervalo de varredura e `forget`; timeout; e a tool única do agente.

Teste ao vivo (manual, com chave real): rode o bot, converse mais de 8 mensagens na mesma thread e confira que o contexto antigo some e o custo por mensagem para de subir; baixe `AGENT_TIMEOUT_S` para 1 e confira o embed "Demorei demais"; use `AGENT_MAX_MODEL_CALLS=1` e confira a mensagem de limite.

A suíte completa tem uma falha esperada sem chaves de API: `tests/test_discord_integration.py::test_bot_intents_configured`.
