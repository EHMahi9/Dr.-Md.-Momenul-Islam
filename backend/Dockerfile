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
    OMP_NUM_THREADS=4 \
    MKL_NUM_THREADS=4 \
    OPENBLAS_NUM_THREADS=4 \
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

# Copy application source, Alembic migrations, and verified corpus assets owned by non-root user
COPY --chown=appuser:appgroup app/ ./app/
COPY --chown=appuser:appgroup alembic.ini ./alembic.ini
COPY --chown=appuser:appgroup alembic/ ./alembic/

# Drop root privileges permanently before model pre-warm, health checks, and serving
USER appuser

# Preload strictly the pinned, SHA-256 verified HuggingFace model snapshots into /opt/hf-cache
# so container restarts do not re-download model weights and closed-allowlist checks pass offline.
RUN if [ "$PRELOAD_HF_MODELS" = "true" ]; then \
      python -c "from huggingface_hub import snapshot_download; from app.services.retrieval_service import APPROVED_HF_MODEL_SPECS, _verify_hf_snapshot_safety; [snapshot_download(repo_id=mid, revision=spec['revision'], allow_patterns=list(spec['files'].keys())) for mid, spec in APPROVED_HF_MODEL_SPECS.items()]; [_verify_hf_snapshot_safety(mid) for mid in APPROVED_HF_MODEL_SPECS]" ; \
    fi

EXPOSE 8000

# Readiness health check (note: checks DB, surgical manifest/embeddings SHA-256, and
# auth secret, plus GEMINI_API_KEY when GENERATION_ENABLED=true; does not establish full viva /turns availability)
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/ready', timeout=8)" || exit 1

# Apply Alembic migrations (idempotent at head) then run single-worker Uvicorn server
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips=127.0.0.1"]
