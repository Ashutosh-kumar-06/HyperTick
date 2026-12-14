FROM python:3.11-slim

WORKDIR /app

COPY orchestrator/pyproject.toml /tmp/orchestrator-pyproject.toml
RUN python -c "import tomllib; print('\\n'.join(tomllib.load(open('/tmp/orchestrator-pyproject.toml', 'rb'))['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt

COPY orchestrator/pyproject.toml ./pyproject.toml
COPY orchestrator/src/ ./src/
COPY scripts/ingest_ticks.py ./scripts/ingest_ticks.py
COPY scripts/data_sources/ ./scripts/data_sources/

RUN pip install --no-cache-dir --no-deps .

CMD ["swarm-run"]
