"""Interface de linha de comando (CLI) para interagir com o Agente localmente com Streaming em tempo real."""

import os
import sys
import time
import warnings

# Suprime avisos de parâmetros padrão de amostragem
warnings.filterwarnings("ignore")

from src.config import settings
from src.agent.graph import create_agent
from src.rag.vector_store import PolicyVectorStore


def setup_knowledge_base():
    """Garante que as políticas estejam indexadas no banco vetorial local."""
    policy_file = os.path.join("data", "raw_policies", "politica_trabalho_remoto.md")
    if os.path.exists(policy_file):
        store = PolicyVectorStore()
        count = store.ingest_file(policy_file)
        print(f"Base de conhecimento inicializada: {count} fragmentos indexados.")


def main():
    print("=" * 60)
    print("🤖 Assistente IA Corporativo (LangGraph ReAct) — Terminal")
    print("=" * 60)
    
    if not settings.gemini_api_key or settings.gemini_api_key == "sua_chave_gemini_aqui":
        print("\n❌ ERRO: GEMINI_API_KEY não configurada!")
        print("Por favor, edite o arquivo .env e insira sua chave gratuita obtida em:")
        print("👉 https://aistudio.google.com/app/apikey\n")
        sys.exit(1)

    print("Indexando base de conhecimento...")
    setup_knowledge_base()
    
    print("\nInicializando agente...")
    agent = create_agent()
    config = {"configurable": {"thread_id": "terminal_user_1"}}

    print("\n✅ Agente pronto com Streaming ativo! Digite sua pergunta (ou 'sair' para encerrar):")
    print("-" * 60)
    print("Exemplos para testar:")
    print("1. 'Quantos dias posso fazer de home office e qual o valor da ajuda de custo?'")
    print("2. 'Qual o status da issue LORENA-101 no Jira?'")
    print("3. 'Quais tarefas estão abertas no projeto LORENA?'")
    print("-" * 60)

    while True:
        try:
            pergunta = input("\nVocê > ").strip()
            if not pergunta:
                continue
            if pergunta.lower() in ["sair", "exit", "quit"]:
                print("Até logo!")
                break

            start_time = time.time()
            print("\nAgente pensando...", end="", flush=True)

            printed_agent_header = False
            tool_called = False

            # Streaming de mensagens do LangGraph
            for chunk, metadata in agent.stream(
                {"messages": [("user", pergunta)]},
                config=config,
                stream_mode="messages"
            ):
                node = metadata.get("langgraph_node")

                # Detecta disparo de ferramentas
                if hasattr(chunk, "tool_call_chunks") and chunk.tool_call_chunks:
                    for tc in chunk.tool_call_chunks:
                        tool_name = tc.get("name")
                        if tool_name:
                            print(f"\n🔧 [Executando ferramenta: {tool_name}...]", flush=True)
                            tool_called = True

                # Exibe o texto de resposta em streaming em tempo real
                elif node == "agent" and hasattr(chunk, "content") and chunk.content:
                    if not printed_agent_header:
                        print("\nAgente > ", end="", flush=True)
                        printed_agent_header = True

                    # Trata caso o content venha como str ou lista de blocos
                    content = chunk.content
                    if isinstance(content, str):
                        sys.stdout.write(content)
                    elif isinstance(content, list):
                        for block in content:
                            if isinstance(block, str):
                                sys.stdout.write(block)
                            elif isinstance(block, dict) and "text" in block:
                                sys.stdout.write(block["text"])
                    sys.stdout.flush()

            elapsed = time.time() - start_time
            print(f"\n\n⏱️ [Tempo total: {elapsed:.2f}s]")

        except KeyboardInterrupt:
            print("\nEncerrando sessão.")
            break
        except Exception as e:
            print(f"\nOcorreu um erro: {e}")


if __name__ == "__main__":
    main()
