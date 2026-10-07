# Fase 4 · Guardrails de saída e de uso

Parte do plano de robustez da arquitetura LLM do agente ACME. A Fase 1 tratou do **cérebro**, a Fase 2 da **orquestração**. Esta fase fecha duas brechas de **segurança**: o que sai do agente para o usuário e o quanto cada usuário pode gastar.

## 1. Objetivo e problema

A Aula 5 descreve cinco camadas de defesa em profundidade. A camada de entrada (regex anti-injeção, sanitização, `mask_pii`) e o privilégio mínimo (única tool é de leitura) já existiam. Faltavam três coisas:

1. **Sem filtro de saída (camada 4).** A resposta do agente ia ao Discord exatamente como o modelo a escreveu. Se um trecho da base (ou uma alucinação) contiver CPF, chave de API ou senha, o bot repassa. É o caminho de **exfiltração de dados** (ameaça 2 da Aula 5): mesmo com a entrada protegida, o dado pode já estar no contexto recuperado.
2. **Vazamento por mensagem de erro.** O `except Exception` genérico enviava `str(e)` ao usuário. Exceções de provedores trazem URL de billing, trechos de chave e detalhes de cota. Isso é informação interna indo para quem não deveria ver.
3. **Sem limite de uso por usuário.** Cada mensagem vira de 1 a 4 chamadas pagas (teto da Fase 2). Sem teto por usuário, um laço de script esgota o crédito: é a **execução fugitiva / abuso de custo** (ameaça 5), agora vista pela porta do usuário e não pelo loop interno.

## 2. O que mudou

| Arquivo | Mudança |
|---|---|
| `src/core/security.py` | Nova `filter_output(text) -> (texto, flags)`. Reusa `mask_cpf` e `mask_secrets` (zero regex nova). Flags: `CPF_MASKED`, `SECRET_MASKED` (dizem *o que* foi mascarado, nunca o conteúdo). |
| `src/core/rate_limiter.py` (novo) | `SlidingWindowRateLimiter`: janela deslizante em memória, thread-safe, relógio injetável, limpeza periódica de usuários inativos. |
| `src/bot/discord_client.py` | `apply_output_filter` aplicado à resposta final; erro genérico com código de referência (`new_error_reference`, `friendly_error_description`, `log_operational_error`); rate limit em `on_message`. |
| `src/core/metrics.py` | `record_guardrail_event(nome)` e chave aditiva `"guardrails"` em `get_metrics()` (`output_masked`, `rate_limited`). Nada existente foi alterado, então dashboard e testes seguem iguais. |
| `src/config.py`, `.env.example` | Bloco "Guardrails (Fase 4)": `RATE_LIMIT_MESSAGES`, `RATE_LIMIT_WINDOW_S`, `OUTPUT_FILTER_ENABLED`. |
| `tests/test_guardrails_fase4.py` (novo) | 20 testes sem rede (seção 7). |

### Onde o rate limit fica no `on_message`

Depois dos comandos administrativos (`!ajuda`, `!custos`, `!metricas`) e antes do guardrail de entrada e do agente. Confirmado no código: esses comandos respondem só com embeds locais (`cost_tracker`, `metrics_collector`) e retornam antes de qualquer chamada ao LLM, então não custam nada e não devem consumir a cota (consultar o painel de custos justamente quando se está perto do limite seria perverso). A mensagem bloqueada responde com um embed educado ("aguarde cerca de Ns"), **não** chama `metrics_collector.record_message` (não houve chamada de LLM) e incrementa apenas o contador `rate_limited`. Mensagem bloqueada também **não consome cota**: insistir não prolonga a espera.

Observação: o rate limit vem depois da criação da thread do Discord (que já acontecia antes dos comandos). Um usuário bloqueado pode, portanto, criar threads vazias ao mandar mensagens em canal público. É barato, mas está registrado como limitação.

### Erro genérico com código de correlação

O usuário vê: "Não consegui processar sua solicitação agora... informe ao suporte o código `a1b2c3d4`". O log recebe `Erro operacional [ref=a1b2c3d4] TipoDaExcecao: mensagem`, com `mask_secrets` aplicado (a chave nunca vai para o log). Sem `exc_info`, de propósito: o traceback imprimiria a mensagem da exceção sem passar pelo mascaramento. A métrica de falha (`record_message(success=False)`) foi mantida.

## 3. Configuração

| Variável | Padrão | Efeito |
|---|---|---|
| `RATE_LIMIT_MESSAGES` | 10 | Mensagens aceitas por usuário dentro da janela |
| `RATE_LIMIT_WINDOW_S` | 60 | Tamanho da janela deslizante (s) |
| `OUTPUT_FILTER_ENABLED` | true | Liga/desliga o filtro de saída (existe para diagnóstico; manter ligado em produção) |

## 4. Defesa em profundidade (Aula 5): o que o projeto tem em cada camada

| Camada | O que existe agora | Fase |
|---|---|---|
| 1. **Input** | `validate_and_sanitize`: normalização Unicode, corte de tamanho, regex de injeção/jailbreak, `mask_pii` na entrada. **Novo:** rate limit por usuário antes de gastar LLM. | existente + 4 |
| 2. **Guardrails no LLM** (prompt e comportamento do modelo) | System prompt com regras de escopo e grounding; limites de chamadas por pergunta (4 de modelo, 3 de tool); resposta amigável ao estourar. Regra "conteúdo recuperado é dado, não instrução" e nota mínima de relevância ficam na Fase 3 (outra branch). | 2 (+3) |
| 3. **Limites de ferramenta** (privilégio mínimo) | Única tool é de leitura (`consultar_politicas_internas`); teto de chamadas de tool; Jira/GitHub fora do agente (slash commands com permissões próprias). | existente + 2 |
| 4. **Filtro de saída** | **Novo:** `filter_output` na resposta final; erros nunca expõem a exceção. | 4 |
| 5. **Observabilidade** | Telemetria por chamada (provedor real, tokens, latência, motivo do fallback), custo por modelo, métricas. **Novo:** contadores `output_masked` e `rate_limited`, log WARNING quando algo é mascarado, código de correlação nos erros. | 1 + 4 |

Mapa para as ameaças: exfiltração de dados é atacada pelas camadas 1 (PII na entrada), 3 (leitura apenas) e 4 (saída); execução fugitiva/custo pelas camadas 2 (tetos do loop, Fase 2), 1 (rate limit, esta fase) e 5 (alertas no FinOps).

## 5. Tradeoffs

### Filtrar no Discord client vs. middleware do agente

| | `discord_client` (escolhido) | Middleware `after_agent` |
|---|---|---|
| Cobertura | Só o caminho Discord (CLI e futura avaliação da Fase 5 não passam) | Todo consumidor do agente |
| Histórico | **Intacto**: o modelo continua vendo a resposta original na próxima volta | A versão mascarada entra no checkpointer; o modelo "vê" `[CPF_PROTEGIDO]` no histórico e pode se confundir |
| Simplicidade/teste | Função pura e testável, sem mexer no grafo | Mexe no grafo recém-estabilizado da Fase 2 |
| Risco de esquecer | Todo novo canal (web, Slack) precisa chamar o filtro | Impossível esquecer |

Escolha: `discord_client`, porque o único canal de produção é o Discord, o grafo da Fase 2 fica intocado e o histórico não é adulterado. A função `filter_output` vive em `security.py` justamente para que um novo canal (ou um middleware futuro) a reuse com uma linha. Se surgir um segundo canal, a decisão deve ser revista.

### Regex vs. detector de PII baseado em modelo

Regex é determinístico, gratuito, rápido e auditável (sabe-se exatamente por que algo foi mascarado). Mas tem falsos negativos (CPF escrito por extenso, com espaços, e-mail e telefone não cobertos hoje) e falsos positivos (a regra de senha mascara `senha: deve ter 8 caracteres`, pois `senha:` seguido de palavra casa). Um detector com modelo (Presidio, NER, LLM-juiz) pega mais, mas adiciona custo, latência, outra dependência e **outro ponto onde o dado sensível trafega** (um LLM-juiz na nuvem receberia exatamente o que se quer proteger). Para este volume e escopo, regex em cima de um conjunto pequeno e de alto sinal é o ponto de partida correto; o dígito verificador do CPF mantém o falso positivo baixo.

### Rate limit em memória

Perde o estado no restart (quem estava no limite ganha cota nova) e **não funciona com várias instâncias** (cada uma teria o seu contador, multiplicando o limite efetivo). Hoje o bot roda em uma instância única, então a simplicidade compensa. Com mais de uma réplica, trocar o dicionário por Redis (`INCR` + `EXPIRE` ou sorted set) mantendo a mesma interface `check(key)`.

### Por usuário vs. global

O limite por usuário impede que um usuário monopolize o crédito, mas **não** protege contra muitos usuários somados (ou contas descartáveis). Um teto global (mensagens por hora do servidor, ou orçamento diário em R$ via `cost_tracker`) seria a segunda barreira. Não foi implementado: exigiria uma decisão de produto sobre o que fazer ao estourar. Fica como próximo passo. Também é por `author.id`, então o limite é o mesmo em DM e canal.

### Código de correlação

Um id aleatório de 8 hex (32 bits) basta para achar uma linha no log, mas não é um id de rastreamento distribuído nem é secreto. Colisão é irrelevante nesse volume. O ganho é suporte conseguir cruzar o relato do usuário com o log sem expor nada ao usuário.

## 6. Limitações

- `mask_cpf` mascara CPF **formatado** (`000.000.000-00`) sem validar dígitos (comportamento existente da entrada, reutilizado). Só o CPF sem pontuação passa pela validação. Números formatados em outro padrão com 3.3.3-2 dígitos seriam mascarados.
- Não cobre e-mail, telefone, endereço, RG, cartão. Não há detecção de dados sensíveis semânticos ("o salário do João é...").
- Segredos só são pegos se seguirem os prefixos conhecidos (`sk-`, `gsk_`, `AIza`, tokens do Discord/GitHub/AWS, `Bearer`, `senha:`).
- O filtro vê só o texto final. Se o modelo escrever o dado fragmentado ("529 982 247 25") ele passa.
- O texto de resposta ao usuário é filtrado, mas o log de console (`print`) da pergunta do usuário continua com o conteúdo bruto da mensagem recebida (comportamento anterior, fora do escopo).
- Rate limit: limitações da seção 5. Bloqueados ainda podem criar threads vazias.

## 7. Como testar

```
venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests/test_guardrails_fase4.py
```

Cobertura (20 testes, sem rede e sem sleep real):

- `filter_output` mascara CPF válido (formatado e cru), chave `gsk_`, `AIza` e `senha:`.
- **Não** mascara datas, "30 dias", "11 horas", protocolo de 11 dígitos, CPF inválido cru, valores em R$, texto vazio.
- Rate limiter com relógio injetável: permite 10, bloqueia a 11ª, libera após a janela, isola usuários, bloqueio não consome cota, limpeza de inativos.
- Erro genérico: a mensagem ao usuário não contém o texto da exceção; o log contém o código e o detalhe com a chave mascarada.
- `on_message` com fakes (canal DM falso, agente falso): resposta filtrada, 11ª mensagem bloqueada antes do agente sem virar métrica de LLM, comandos administrativos não consomem cota, exceção do agente não vaza.

Teste manual: no Discord, enviar 11 mensagens em um minuto (ou baixar `RATE_LIMIT_MESSAGES=2`) e conferir o embed de espera; forçar um erro (chave inválida sem fallback) e conferir que o embed mostra só o código, que aparece no log.
