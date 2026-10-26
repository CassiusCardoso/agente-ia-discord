# Imagem base oficial leve
FROM python:3.12-slim

# Evita geração de .pyc e força flush imediato dos prints
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Instala dependências de compilação mínimas
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copia e instala dependências Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Baixa o modelo de embeddings na build (cache estável): evita baixar ~240 MB a cada start
ENV FASTEMBED_CACHE_PATH=/app/.fastembed_cache
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')"

# Copia todo o código-fonte
COPY . .

# Expõe a porta HTTP configurada
EXPOSE 8080

# Inicia os serviços (Web Health Probe + Discord Bot)
CMD ["python", "-m", "src.bot.runner"]
