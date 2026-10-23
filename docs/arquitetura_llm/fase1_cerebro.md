# Fase 1 · Cérebro confiável e visível

Parte do plano de robustez da arquitetura LLM do agente ACME. Esta fase trata do **cérebro** (o LLM) e da **observabilidade** das chamadas a ele.

## 1. Objetivo e problema

Nos estudos da certificação, o agente tem três componentes: **LLM = cérebro**, tools = mãos, orquestração = loop. A Aula 5 descreve 5 camadas de defesa em profundidade, e a **camada 5 é observabilidade**: o que não se enxerga não se protege nem se otimiza.

Em produção, o bot caiu **silenciosamente da Gemini para a Groq 3 vezes**, e ninguém percebeu:

1. **Chave inválida** da Gemini.
2. **Modelo inexistente** (HTTP 404).
3. **Saldo pré-pago zerado** (HTTP 402).

O `with_fallbacks` fez o seu trabalho (o usuário recebeu resposta), mas o sistema escondeu o problema:

- As métricas usavam `provider=settings.llm_provider` (o provedor *configurado*, não o que *respondeu*).
- Os tokens vinham só de `response["messages"][-1]`: a 1ª chamada do loop ReAct (a que decide chamar a tool) sumia da conta.
- O custo usava `settings.default_model`, cujo preço nem existia em `MODEL_PRICING` (caía no preço `default`).
- O ramo Claude usava um modelo aposentado e o parâmetro errado (`max_tokens_to_sample`).
- Com os `max_retries` padrão dos SDKs, cada falha demorava para acionar o fallback.

## 2. O que mudou

| Arquivo | Mudança |
|---|---|
| `src/config.py` | `LLM_CHAIN`, `LLM_TIMEOUT_S`, `CEREBRAS_API_KEY`, `CEREBRAS_MODEL`, `ANTHROPIC_MODEL`; `DEFAULT_MODEL` passa a `gemini-3.1-flash-lite`. Métodos `has_provider_key()` e `resolved_llm_chain()`. |
| `src/core/llm_factory.py` | Registro de provedores (Gemini, Groq, Cerebras, Claude). Funções públicas `get_llm_chain()`, `resolve_chain_names()`, `describe_chain()`, `provider_for_model()`. `get_llm()` continua existindo. |
| `src/core/llm_telemetry.py` (novo) | `LLMTelemetryHandler` (callback por modelo) e `summarize_turn_usage()`. |
| `src/core/cost_tracker.py` | Preços corretos por modelo; rodapé do relatório sem afirmar modelo fixo. |
| `src/core/metrics.py` | Conta gemini, groq, cerebras e anthropic. `provider_distribution` mantém as chaves antigas e ganha `cerebras_requests` e `anthropic_requests`. |
| `src/bot/discord_client.py` | Tokens de todas as chamadas do turno, custo por modelo real, `record_message(provider=<real>)`; `on_ready` imprime a cadeia. |
| `requirements.txt`, `.env.example` | `langchain>=1.4`, `langgraph>=1.2`, `langchain-openai`; documentação das novas variáveis. |

### Decisões

- **Cadeia explícita.** `LLM_CHAIN=gemini,groq,cerebras` define a ordem. Se vazio, deriva do `LLM_PROVIDER` (ele primeiro, depois gemini/groq/cerebras que tiverem chave), mantendo compatibilidade com `.env` antigos.
- **`anthropic` só entra se listado explicitamente no `LLM_CHAIN`.** Nunca por derivação automática, mesmo com `ANTHROPIC_API_KEY` presente: Claude cobra por token e um fallback inesperado geraria gasto sem aviso. O pacote `langchain-anthropic` é opcional e importado só quando necessário; se ausente, o provedor é pulado com log.
- **Provedor sem chave é pulado** (com WARNING), em vez de derrubar o bot. Se nada sobrar, `ValueError("Nenhuma chave de LLM válida encontrada! ...")`.
- **Só provedores que não treinam com dados do cliente**: Gemini pago, Groq, Cerebras, Anthropic. Não há Mistral, OpenRouter grátis nem Gemini grátis.
- **`max_retries=0` e `timeout=LLM_TIMEOUT_S`** em todos os modelos: a falha aparece rápido e o fallback assume.
- **Telemetria por callback** anexado a cada modelo, não a uma camada acima: ela enxerga cada tentativa, inclusive as que falham e são absorvidas pelo fallback.
- **Provedor real** vem de `response_metadata["model_name"]` de cada AIMessage, mapeado por `provider_for_model()`.
- **Soma do turno**: `response["messages"]` contém o histórico inteiro da thread (checkpointer), então `summarize_turn_usage()` soma só as AIMessages **depois da última HumanMessage**.
- **Preços** (US$ por 1M tokens, entrada/saída): `gemini-3.1-flash-lite` 0,25/1,50; `gemini-3.5-flash-lite` 0,30/2,50; `gemini-3.5-flash` 1,50/9,00; `openai/gpt-oss-120b` (Groq) 0,15/0,60; `gpt-oss-120b` (Cerebras) 0,35/0,75; `claude-haiku-4-5` 1,00/5,00. O valor esperado em `tests/test_cost_tracker.py` mudou de 0,375 para 1,75 (1M in + 1M out do `gemini-3.1-flash-lite`) porque o preço anterior (0,075/0,30) estava errado: é uma correção, não uma regressão.

## 3. Como configurar (`.env`)

```env
LLM_CHAIN=gemini,groq,cerebras     # ordem de prioridade; vazio = derivar do LLM_PROVIDER
LLM_PROVIDER=gemini                # usado só se LLM_CHAIN estiver vazio
LLM_TIMEOUT_S=30
DEFAULT_MODEL=gemini-3.1-flash-lite
GEMINI_API_KEY=...                 # DEVE ser de projeto com faturamento ativo
GROQ_API_KEY=...
GROQ_MODEL=openai/gpt-oss-120b
CEREBRAS_API_KEY=...               # opcional
CEREBRAS_MODEL=gpt-oss-120b
# Claude só se listado no LLM_CHAIN (e `pip install langchain-anthropic`):
# LLM_CHAIN=gemini,groq,anthropic
ANTHROPIC_API_KEY=...
ANTHROPIC_MODEL=claude-haiku-4-5
```

**Atenção:** o plano grátis do Gemini usa os dados enviados para treino. Como o bot consulta documentos internos, a chave precisa ser de um projeto com faturamento.

Ao subir, o bot imprime a cadeia efetiva, por exemplo: `Cadeia de LLM: gemini:gemini-3.1-flash-lite -> groq:openai/gpt-oss-120b | Fallback=True`.

## 4. Como ler os logs

Logger `llm.telemetry` (configure o nível INFO para ver os sucessos).

Chamada bem-sucedida:

```
INFO llm.telemetry llm_ok provider=gemini model=gemini-3.1-flash-lite tokens_in=1840 tokens_out=212 latency_ms=1630
```

Falha com fallback assumindo (WARNING, seguido de um `llm_ok` do provedor seguinte):

```
WARNING llm.telemetry llm_error provider=gemini model=gemini-3.1-flash-lite latency_ms=412 reason="ClientError: 402 prepayment credits depleted" -> se houver provedor seguinte na cadeia, o fallback assume a chamada
INFO llm.telemetry llm_ok provider=groq model=openai/gpt-oss-120b tokens_in=1790 tokens_out=198 latency_ms=890
```

O motivo passa por `mask_secrets` (chaves de API não vazam) e é truncado em 200 caracteres. Recomenda-se alertar em qualquer `llm_error` do provedor primário.

No console do bot, a linha de FinOps agora mostra o número de chamadas, os modelos que responderam e o custo somado por modelo. No dashboard, o provedor contabilizado é o que respondeu.

## 5. Tradeoffs

- **`max_retries=0`**: troca rápido para o fallback, mas desiste de erros transitórios (um 429 ou 503 de 1 segundo vira troca de provedor). Aceito porque o fallback é mais barato que a espera e, agora, a troca é visível. Se houver troca excessiva por erro transitório, considerar 1 retry só no primário.
- **Callback por modelo vs. middleware (Fase 2)**: o callback já resolve a visibilidade sem migrar o agente. Na Fase 2, `create_agent` traz `ModelFallbackMiddleware`/`ModelRetryMiddleware`; o callback continua válido e complementar.
- **Custo estimado vs. faturado**: o custo vem de tabela interna (`MODEL_PRICING`) e dos tokens reportados; não inclui cache, tokens de raciocínio faturados à parte nem mudanças de preço. A fonte de verdade é a fatura do provedor.
- **Manter `with_fallbacks` nesta fase**: evita mexer em `graph.py` (escopo da Fase 2). Limitação: o fallback do `with_fallbacks` acontece por chamada de modelo, não por turno inteiro do agente.
- **`anthropic` só explícito**: custo previsível, ao preço de exigir uma ação consciente para ter Claude como último recurso.
- **Timeout de 30 s**: protege contra travamento, mas um modelo lento porém saudável também será abandonado; ajuste via `LLM_TIMEOUT_S`.

## 6. Limitações conhecidas

- O `tokens` do `llm_ok` vem de `usage_metadata`; se o provedor não reportar, aparece 0.
- Se a mesma resposta vier de modelos com nomes iguais em provedores diferentes, `provider_for_model()` usa a heurística (`openai/gpt-oss-120b` = Groq; `gpt-oss-120b` = Cerebras). Modelos fora da configuração e sem prefixo podem ficar como `None`; nesse caso o dashboard usa o `LLM_PROVIDER`.
- `track_usage` conta uma "requisição" por modelo usado no turno (um turno com 2 modelos soma 2 requisições no FinOps).
- Os caminhos de falha em `discord_client.py` ainda registram `provider=settings.llm_provider` (não há resposta para identificar o provedor).
- Sem limite de chamadas do loop, corte de histórico, nota mínima do RAG, filtro de saída ou rate limit: ficam para as Fases 2 a 5.

## 7. Como testar

Sem rede e sem chaves reais:

```
venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_llm_chain.py tests/test_cost_tracker.py tests/test_metrics.py tests/test_llm_connection.py
```

`tests/test_llm_chain.py` cobre: ordem via `LLM_CHAIN`, derivação sem anthropic, anthropic só explícito, provedor sem chave pulado, pacote ausente, `max_retries=0`, `timeout`, fallback com modelos falsos (primário lança erro, secundário responde, handler loga o erro sem vazar a chave), `summarize_turn_usage` ignorando turnos anteriores e custo por modelo.

A suíte completa tem uma falha esperada sem chaves de API: `tests/test_discord_integration.py::test_bot_intents_configured`.

Teste ao vivo (manual, com chave real): perguntar "Como funciona a solicitação de férias?" e conferir no log o provedor, os tokens das duas chamadas do ReAct e o custo; invalidar a `GEMINI_API_KEY` localmente e conferir que a Groq responde e o WARNING mostra o motivo.
