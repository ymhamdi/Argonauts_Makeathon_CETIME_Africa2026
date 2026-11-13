# Build from the repo root:  docker build -f gateway/Dockerfile .
# (infra/docker-compose.yml does this with profile "gateway")
FROM python:3.12.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY security/pyproject.toml security/
COPY security/argosec security/argosec
COPY gateway/pyproject.toml gateway/
COPY gateway/argogw gateway/argogw
# editable: argosec finds contract/ relative to /app
RUN pip install --no-cache-dir -e ./security -e ./gateway

# contract/ and security/devices.json are mounted read-only by compose, so a new
# device key or site change needs no rebuild
COPY contract contract
COPY security/devices.json security/devices.json

RUN useradd --system --uid 10001 argonauts && mkdir /data && chown argonauts /data
USER argonauts
ENV ARGONAUTS_ENV_FILE=/nonexistent GATEWAY_DB=/data/argonauts.db

CMD ["python", "-m", "argogw.main"]
