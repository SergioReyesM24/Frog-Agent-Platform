FROM python:3.12-slim@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1 AS tests

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/test-venv/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /opt/test-requirements.txt
COPY requirements-docker.lock /opt/test-constraints.txt
RUN python -m venv /opt/test-venv \
    && /opt/test-venv/bin/python -m pip --disable-pip-version-check install --no-cache-dir -c /opt/test-constraints.txt -r /opt/test-requirements.txt

WORKDIR /workspace
COPY app ./app
COPY tests ./tests
COPY frontend/src ./frontend/src
COPY prompts ./prompts
COPY workflows ./workflows
COPY config.example.json ./config.example.json
COPY scripts/prepare_alpha_candidate.py ./scripts/prepare_alpha_candidate.py

CMD ["python", "-m", "pytest", "-q"]
