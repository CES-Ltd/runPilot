FROM python:3.11-slim AS base

WORKDIR /app
COPY pyproject.toml .
RUN pip install --no-cache-dir .

COPY src/ src/
COPY config/ config/
COPY proto/ proto/

RUN pip install --no-cache-dir . && \
    python -m grpc_tools.protoc \
    -I proto --python_out=src/runpilot/proto_gen \
    proto/runpilot/telemetry/v1/telemetry.proto || true

CMD ["runpilot", "start", "--config", "config/runpilot.yaml"]
