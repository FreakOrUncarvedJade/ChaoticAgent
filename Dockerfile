# SSA backend image: one image, seven services (orchestrator/constraints/solver/data/eval/workforce/audit).
# The service entrypoint is chosen per container in docker-compose.yml.
FROM python:3.12-slim

# Override for a faster mirror, e.g.
#   docker compose build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple
ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL}

WORKDIR /app

# Package sources only; tests/docs/data are excluded via .dockerignore.
COPY pyproject.toml ./
COPY common ./common
COPY constraints ./constraints
COPY solver ./solver
COPY data_service ./data_service
COPY evalsvc ./evalsvc
COPY orchestrator ./orchestrator
COPY workforce ./workforce
COPY audit_service ./audit_service

# Installs runtime dependencies from pyproject plus the packaged data files
# (constraints/templates/*.json, common/prompts/*.md, constraints/policy/clauses.jsonl).
RUN pip install . \
    && useradd --create-home --uid 10001 ssa \
    && mkdir -p /app/artifacts \
    && chown -R ssa:ssa /app/artifacts

USER ssa
WORKDIR /app

EXPOSE 8000 8001 8002 8003 8004 8005 8007

CMD ["python", "-m", "uvicorn", "orchestrator.service:app", "--host", "0.0.0.0", "--port", "8000"]
