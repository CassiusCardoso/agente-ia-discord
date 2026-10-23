"""Indexa no Chroma os documentos da base ativa (RAG_BASE).

Uso:
    python scripts/ingerir_base.py            # indexa o que ainda não está indexado
    python scripts/ingerir_base.py --reset    # reindexa tudo (força recarga)

RAG_BASE=demo (padrão) usa data/demo_knowledge/ e chroma_db_demo/.
RAG_BASE=real usa data/curated_knowledge/ e chroma_db/.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reset", action="store_true", help="reindexa todos os documentos")
    args = ap.parse_args()

    from src.config import settings
    from src.rag.vector_store import PolicyVectorStore

    paths = settings.rag_paths()
    store = PolicyVectorStore()
    print(f"RAG_BASE={settings.rag_base} docs={paths['knowledge_dir']} chroma={store.persist_directory} colecao={store.collection_name}")
    n = store.ingest_directory(paths["knowledge_dir"], force_reload=args.reset)
    print(f"{n} fragmentos novos indexados.")


if __name__ == "__main__":
    main()
