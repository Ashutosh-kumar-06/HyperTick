FROM python:3.11-slim

WORKDIR /app

COPY orchestrator/pyproject.toml ./pyproject.toml
COPY orchestrator/src/ ./src/
COPY scripts/data_sources/ ./scripts/data_sources/

RUN pip install --no-cache-dir .

CMD ["swarm-run"]
