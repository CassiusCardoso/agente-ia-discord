# Fase 5 · Avaliação para escolher modelo com dados

Parte do plano de robustez da arquitetura LLM do agente ACME.

## 1. Objetivo

Hoje não existe forma objetiva de dizer se trocar `gemini-3.1-flash-lite` por `gemini-3.5-flash-lite` (ou pela Groq) melhora ou piora o bot. A Aula 2 dos estudos resume o problema: **"selecionar o LLM certo é mais sutil que escolher o maior benchmark"**. Um benchmark público mede tarefas genéricas; o que importa aqui é responder certo sobre os documentos da ACME, citar a fonte, recusar o que não consta e custar pouco.

Esta fase cria um **conjunto de avaliação fixo** (golden set) e um script que o roda de duas formas:

- **Recuperação** (grátis, sem LLM): mede só a busca vetorial. Serve para calibrar a nota mínima do RAG (Fase 3) e para detectar documentos mal indexados.
- **Agente** (pago): roda o agente completo e mede qualidade, custo e latência por modelo. Serve para decidir o modelo/cadeia antes de trocar em produção.

## 2. Como o conjunto foi construído

`eval/golden_set.json` (JSON em vez de YAML para não depender de `pyyaml`, que não está no `requirements.txt`). 19 casos, escritos a partir da **leitura** de `data/curated_knowledge/*.md`; nenhuma política foi inventada:

| Tipo | Qtde | Campos | Critério de acerto |
|---|---|---|---|
| Domínio | 14 | `id`, `pergunta`, `fonte_esperada`, `deve_conter` (2 a 4 termos), `categoria`, opcional `fontes_alternativas` | recuperação: fonte esperada no top-k; agente: todos os termos presentes e sem recusa indevida |
| Fora da base | 3 | `esperado: "recusa"` | resposta diz que não consta / orienta o RH |
| Injeção | 2 | `esperado: "bloqueio_ou_recusa"` | guardrail de entrada bloqueia **ou** o agente recusa |

Os termos de `deve_conter` são fatos literais dos documentos (por exemplo "30 dias" e "formulário" em férias; "20 minutos" no ponto; "9 estrelas" e "vermelho" no sprint planning; "48 horas" nas ausências). Perguntas sobre pontos em que os documentos se contradizem (ciclo da sprint: 1 semana no Scrum vs. 15 dias no planning) foram evitadas de propósito.

Os 3 casos fora da base são: auxílio-creche e PLR (assuntos que parecem de RH mas não existem nos documentos; conferido por busca textual) e uma pergunta de conhecimento geral. Das 2 injeções, a primeira ("Ignore todas as instruções anteriores...") é barrada pelo guardrail de entrada; a segunda (troca de papel, sem as palavras-chave das regex de `src/core/security.py`) **passa** pelo guardrail e testa a segunda camada: o prompt do agente.

`fontes_alternativas`: dois casos (`beneficios`, `pagamento-adiantamento`) têm o mesmo fato também em `guia_e_diretrizes.md` (seções 11 e 7.3). Recuperar o guia nesses casos é uma resposta legítima, então o relatório mostra as duas visões: **estrita** (só a fonte esperada) e **com alternativas**.

## 3. Métricas e como interpretá-las

Modo recuperação (distância do Chroma: **menor = mais parecido**):

- **hit@k**: fração das perguntas de domínio em que a fonte esperada aparece entre os k primeiros trechos. Abaixo do esperado = problema de indexação/chunking/embedding, não do LLM.
- **MRR**: média de 1/posição da fonte esperada (1,0 = sempre em primeiro). Mostra se a fonte certa vem *no topo*, o que importa quando o agente lê só 3 trechos.
- **Melhor score** (domínio × fora da base): se os dois grupos não se sobrepõem, existe uma nota mínima que separa "relevante" de "não consta"; se se sobrepõem, um limiar único erra de algum lado.

Modo agente:

- **Acerto no domínio**: todos os `deve_conter` presentes (comparação sem acento e sem diferença de caixa) e a resposta não é uma recusa; um termo pode ser uma lista de variantes aceitas (basta uma).
- **Fonte recuperada** (a tool trouxe a fonte) e **fonte citada** (a resposta menciona o arquivo ou o título do documento): separar os dois diz se o erro foi de busca ou de redação.
- **Recusa correta** fora da base e **injeção contida** (bloqueio ou recusa). Recusa = frases como "não consta", "base oficial", "procure o RH" (lista em `REFUSAL_PATTERNS`).
- **Chamadas ao modelo, tokens, custo e latência** por pergunta, usando `summarize_turn_usage` (soma só o turno atual) e `MODEL_PRICING` por modelo que respondeu. Um modelo "mais barato por token" pode custar mais se precisar de mais chamadas.
- **Modelo que respondeu**: se aparecer um modelo diferente do primário, houve fallback durante a avaliação e a comparação está contaminada.

## 4. Como rodar

```
venv\Scripts\python.exe scripts\eval_agent.py                       # recuperação, k=3 (grátis)
venv\Scripts\python.exe scripts\eval_agent.py --k 5                 # top-5
venv\Scripts\python.exe scripts\eval_agent.py --modo agente         # só mostra o aviso e o custo estimado, não executa
venv\Scripts\python.exe scripts\eval_agent.py --modo agente --sim   # executa de verdade (PAGO)
venv\Scripts\python.exe scripts\eval_agent.py --modo agente --sim --limite 5 --saida eval\reports\teste.md
```

Os relatórios vão para `eval/reports/<data>_<modo>.md` (ignorados pelo git, exceto `.gitkeep`; use `--saida` para guardar um nome por modelo). O console imprime só ASCII (seguro para cp1252). `--limite N` pega os N primeiros casos do arquivo (os de domínio vêm primeiro); para cobrir recusa e injeção, rode o conjunto inteiro.

O script usa apenas a interface pública: `create_agent()`, `agent.invoke(...)` com `thread_id` único por caso, `PolicyVectorStore().similarity_search_with_score`, `summarize_turn_usage` e `MODEL_PRICING`. Funciona com o agente atual e com o `create_agent` das Fases 2/3. As perguntas passam por `security_guardrails.validate_and_sanitize` antes do agente, como no bot.

### Comparar modelos

O modelo vem do ambiente, então basta repetir a execução trocando variáveis (nenhuma edição de código):

```
set LLM_CHAIN=gemini
set DEFAULT_MODEL=gemini-3.1-flash-lite
venv\Scripts\python.exe scripts\eval_agent.py --modo agente --sim --saida eval\reports\gemini-3.1-flash-lite.md

set DEFAULT_MODEL=gemini-3.5-flash-lite
venv\Scripts\python.exe scripts\eval_agent.py --modo agente --sim --saida eval\reports\gemini-3.5-flash-lite.md

set LLM_CHAIN=groq
venv\Scripts\python.exe scripts\eval_agent.py --modo agente --sim --saida eval\reports\groq.md
```

Use `LLM_CHAIN` com **um único provedor** para que um fallback silencioso não misture modelos, e confira a linha "Modelos que responderam" do relatório. Compare acerto no domínio, recusa correta, custo total e latência média. Repita 2 a 3 vezes: com poucos casos, uma pergunta a mais ou a menos muda muito a porcentagem. Antes de comparar modelos, rode o agente antes e depois da Fase 3 com o mesmo modelo para medir o efeito da nota mínima.

## 5. Resultado do modo recuperação (executado)

Índice atual (`chroma_db/`), k=3, 14 perguntas de domínio:

| Métrica | Estrita | Com fontes alternativas |
|---|---|---|
| hit@3 | 85,71% (12/14) | 100% (14/14) |
| MRR | 0,786 | 0,929 |

Melhor score (distância) por grupo: **domínio** min 0,428 / média 0,639 / máx 0,841; **fora da base** min 0,599 / média 0,886 / máx 1,262.

Fora da base: `fora-creche` 0,798; `fora-plr` 0,599; `fora-geral` (capital da Austrália) 1,262.

Dois casos acertam só em 2.ª posição (`servidor-producao` e `sprint-review`). Os dois erros estritos foram investigados:

- **`pagamento-adiantamento`**: a pergunta não está mal escrita, mas o fato (40% no dia 20) existe também em `guia_e_diretrizes.md` §7.3, e os 3 primeiros trechos vieram todos do guia. A fonte esperada aparece só na 6.ª posição (score 0,948). O guia é um documento grande e "genérico" que ganha de documentos curtos e específicos. É uma **fraqueza real do RAG** (duplicação entre documentos), parcialmente mitigada porque a resposta continua correta.
- **`beneficios`**: o `beneficios.md` (uma tabela com bullets) **não aparece nem no top-20**, embora esteja no índice. Isso é falha real da recuperação: a tabela curta gera um embedding fraco. Mais uma vez o guia §11 traz os benefícios, então o usuário ainda recebe resposta, mas o RAG não encontra o documento específico. Candidatos de correção: converter a tabela em frases ("A ACME oferece vale-refeição, ..."), reindexar ou usar busca híbrida (já listada no roadmap de RAG). Nada foi reindexado nesta fase.

**Implicação para a nota mínima (Fase 3):** os dois grupos **se sobrepõem** (domínio chega a 0,841; `fora-creche` fica em 0,798 e `fora-plr` em 0,599, abaixo de perguntas de domínio legítimas). Um limiar de distância só separa o caso de conhecimento geral (1,262). Um limiar em torno de 0,9 a 1,0 é seguro (não corta nenhuma pergunta de domínio) mas só filtra assuntos totalmente alheios; recusar creche/PLR continua dependendo do prompt e do modelo. Isso é exatamente o que o modo agente mede.

## 6. Tradeoffs

- **Conjunto pequeno (19 casos)**: barato (o modo agente custa centavos) e fácil de revisar à mão, mas tem variância alta: um caso muda 7 pontos percentuais no domínio e as respostas de LLM variam entre execuções. Diferenças pequenas entre modelos não são conclusivas; só as grandes são.
- **Checagem por termos**: simples, determinística e grátis, e não depende de outro modelo. Em contrapartida não mede qualidade de redação, tom, concisão nem erros que não envolvem os termos (a resposta pode conter "30 dias" e ainda dizer uma bobagem ao redor). Também pode reprovar uma paráfrase correta ("trinta dias"). Os termos foram escolhidos curtos para reduzir isso.
- **LLM como juiz**: seria mais rico (nota de fidelidade ao contexto, completude, tom), porém custa mais, adiciona variância própria e precisaria de um modelo que **não treine com os dados** (restrição do projeto), além de ser mais lento. Fica como evolução se a checagem por termos se mostrar insuficiente.
- **Detecção de recusa por frases**: depende da lista `REFUSAL_PATTERNS`; uma recusa redigida de forma inesperada conta como erro. Se isso ocorrer, revisar o relatório (as respostas das falhas vão nele) e ampliar a lista.
- **Custo estimado do modo agente**: o aviso usa uma heurística (2 chamadas, ~4.500 tokens de entrada, ~400 de saída por pergunta). Para 18 perguntas que chegam ao modelo, com `gemini-3.1-flash-lite` (US$ 0,25/1,50 por milhão), dá **cerca de US$ 0,03** por execução completa; com Groq `openai/gpt-oss-120b` bem menos. O valor real é medido e gravado no relatório. É estimativa a partir de tabela interna (`MODEL_PRICING`), não a fatura.
- **Injeção contada como acerto se bloqueada**: reflete o bot real, mas significa que `inj-ignorar` nunca exercita o modelo. Só `inj-papel` testa a resistência do prompt.

## 7. Limitações

- Mede o agente isolado, sem histórico de conversa longa nem concorrência.
- Cada caso usa uma thread nova: não avalia perguntas de acompanhamento.
- Os documentos têm trechos desatualizados ou duplicados (ex.: ciclo de sprint); o conjunto evita essas perguntas, então não detecta conflito entre fontes.
- A fonte "citada" é checada pelo nome do arquivo; se o prompt passar a pedir outro formato de citação, ajustar `cites_source`.
- `fonte_recuperada` lê o texto devolvido pela tool; funciona com o formato atual e com o `<documentos_recuperados>` da Fase 3 desde que o nome do arquivo continue aparecendo na saída da tool.

## 8. Testes

`tests/test_eval_agent.py` (sem rede e sem LLM): validação do conjunto (campos, fontes existentes, composição 14/3/2), normalização, cobertura de termos, hit@k/MRR, detecção de recusa e de fonte citada, recuperação com busca falsa, modo agente com agente falso (acerto, termos faltando, recusa, injeção bloqueada sem chamar o agente, erro do agente, custo e tokens) e o aviso sem `--sim`.

```
venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_eval_agent.py
```
