# frontend build stage — Node is build-time only, nothing lands on the edge
FROM node:20-alpine AS fe
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install
COPY frontend/ .
RUN npm run build -- --outDir dist

FROM python:3.11-slim AS base

RUN adduser --system --no-create-home runpilot

WORKDIR /app
COPY pyproject.toml .
COPY src/ src/
COPY config/ config/
COPY proto/ proto/
COPY --from=fe /fe/dist src/runpilot/api/static

# [ai,streams] so the container matches the documented feature set
RUN pip install --no-cache-dir '.[ai,streams]' && \
    python -m grpc_tools.protoc \
    -I proto --python_out=src/runpilot/proto_gen \
    proto/runpilot/telemetry/v1/telemetry.proto || true

RUN mkdir -p /app/data && chown runpilot /app/data

USER runpilot

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health')" || exit 1

CMD ["runpilot", "start", "--config", "config/runpilot.yaml"]
