#!/usr/bin/env bash
set -euo pipefail

PROTO_DIR="proto"
OUT_DIR="src/runpilot/proto_gen"

mkdir -p "$OUT_DIR"

python -m grpc_tools.protoc \
    -I "$PROTO_DIR" \
    --python_out="$OUT_DIR" \
    "$PROTO_DIR/runpilot/telemetry/v1/telemetry.proto"

touch "$OUT_DIR/__init__.py"
echo "Protobuf codegen complete → $OUT_DIR/"
