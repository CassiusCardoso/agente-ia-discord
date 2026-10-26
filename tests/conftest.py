"""Configuração comum dos testes.

Os testes usam SEMPRE embeddings locais (fastembed, requirements-dev.txt): sem rede, sem custo e
sem mandar nenhum documento (inclusive da base real) para a API do Gemini. Definido antes de
qualquer import de src.config, que lê o ambiente uma vez.
"""

import os

os.environ["EMBEDDING_PROVIDER"] = "local"
