# Módulo 4 — Latência, Performance & Streaming em Agentes (Oracle ➔ Prática)

> **Dica para o NotebookLM:** Suba este arquivo com as anotações da Oracle sobre OCI Generative AI Performance, Latency e Inference Optimization.

---

## 1. Por que Agentes Autônomos demoram mais que Chatbots Simples?

No exame da Oracle e em sistemas de produção, entender a diferença entre **Single-Turn LLM** e **Multi-Hop Agent** é fundamental:

```mermaid
sequenceDiagram
    autonumber
    actor User as Usuário
    participant Runtime as Nosso Agente (LangGraph)
    participant LLM as Modelo (Gemini / Claude)
    participant Tool as Ferramenta (Vector DB / RAG)

    User->>Runtime: "Com quanta antecedência peço férias?"
    Note over Runtime,LLM: Salto 1 (Hop 1): Decisão de Raciocínio
    Runtime->>LLM: Prompt + Ferramentas disponíveis
    LLM-->>Runtime: Tool Call: consultar_politicas_internas("antecedência férias")
    
    Note over Runtime,Tool: Salto 2 (Hop 2): Execução Local
    Runtime->>Tool: Executa busca
    Tool-->>Runtime: "...antecedência mínima de 30 dias..."

    Note over Runtime,LLM: Salto 3 (Hop 3): Síntese Final
    Runtime->>LLM: Pergunta + Histórico + Resultado da Tool
    LLM-->>User: "As férias devem ser pedidas com 30 dias de antecedência..."
```

### O Custo da Latência:
- Um chatbot comum faz **1 requisição HTTP** ao LLM.
- Um agente ReAct faz **pelo menos 2 requisições completas** ao LLM (uma para decidir a ferramenta e outra para sintetizar a resposta com os dados obtidos).
- Se cada chamada demorar ~2 segundos, a resposta final levará entre 4 e 6 segundos.

---

### Quando tirar o LLM do caminho:
- Se a ação do usuário tem opções **finitas e conhecidas**, um menu/botão chama a API diretamente: **0 saltos ao LLM**, latência de uma única chamada HTTP e formato sempre igual.
- No projeto, o status de sprint/backlog do Jira saiu do agente e virou o menu `/jira` (antes: 2–7 s e respostas verbosas; depois: ~1 chamada ao Jira). Ver `docs/jira_menu/`.

---

## 2. Conceitos Críticos Cobrados no Exame da Oracle

1. **TTFT (Time to First Token):**
   - O tempo decorrido entre o envio da mensagem e a chegada do primeiro token gerado.
   - Sem **Streaming**, o TTFT é igual ao tempo total da resposta (o usuário fica olhando para uma tela estática por 6 segundos).
   - Com **Streaming**, o TTFT cai para centenas de milissegundos, porque o texto começa a ser transmitido imediatamente token a token.

2. **Model Cascading / Routing (Roteamento de Modelos):**
   - Usar um modelo ultra-rápido e econômico (ex: `gemini-flash-lite` ou modelos compactos no OCI) para o roteamento e seleção de ferramentas.
   - Usar modelos maiores apenas quando necessária síntese analítica profunda.

3. **Inference Caching (Prompt Caching):**
   - OCI e provedores modernos permitem fazer cache dos prefixos estáticos do prompt (instruções do sistema, documentação de tools), reduzindo o tempo de pré-enchimento (*pre-fill time*) e custos de tokens.

---

## 3. O que implementamos no projeto para resolver

No arquivo [`src/agent/cli.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/agent/cli.py):
- Substituímos a chamada bloqueante `agent.invoke()` por `agent.stream(..., stream_mode="messages")`.
- Mostramos feedback visual imediato no momento exato em que o agente decide chamar uma ferramenta: `🔧 [Executando ferramenta: ...]`.
- Os tokens da resposta são descarregados instantaneamente no terminal conforme são produzidos, gerando a sensação de resposta imediata.
