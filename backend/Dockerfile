# Lightweight Python 3.12 deployment image aligned with validated Stage 3.2-B.4.20 RC runtime
FROM python:3.12-slim

ARG PRELOAD_HF_MODELS=true

# Set deterministic runtime, HF cache, and CPU threading environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    HOST=0.0.0.0 \
    ENVIRONMENT=production \
    HF_HOME=/opt/hf-cache \
    OMP_NUM_THREADS=1 \
    TOKENIZERS_PARALLELISM=false

WORKDIR /app

# Create non-root runtime identity with stable UID/GID and writable cache directory
RUN groupadd --system --gid 10001 appgroup && \
    useradd --system --uid 10001 --gid appgroup --create-home --home-dir /home/appuser appuser && \
    mkdir -p /opt/hf-cache && \
    chown -R appuser:appgroup /app /opt/hf-cache

# Install CPU-only PyTorch and constrained Python dependencies cleanly
COPY requirements.txt .
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt

# Copy application source and verified corpus assets owned by non-root user
COPY --chown=appuser:appgroup app/ ./app/

# Drop root privileges permanently before model pre-warm, health checks, and serving
USER appuser

# Preload both required HuggingFace neural models into /opt/hf-cache when enabled
# so container restarts do not re-download model weights; when false, mount a
# populated or writable persistent cache volume at /opt/hf-cache.
RUN if [ "$PRELOAD_HF_MODELS" = "true" ]; then \
      python -c "from sentence_transformers import SentenceTransformer, CrossEncoder; SentenceTransformer('intfloat/multilingual-e5-small', device='cpu'); CrossEncoder('BAAI/bge-reranker-v2-m3', device='cpu', max_length=512)" ; \
    fi

EXPOSE 8000

# Readiness health check (note: checks DB, surgical manifest/embeddings SHA-256, and
# GEMINI_API_KEY only when GENERATION_ENABLED=true; does not establish full viva /turns availability)
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/ready', timeout=8)" || exit 1

# Single-worker Uvicorn server (prevents duplicating ~2 GiB neural model footprint across workers)
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
