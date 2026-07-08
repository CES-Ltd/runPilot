#!/usr/bin/env bash
exec uv run runpilot start -c "${1:-config/runpilot.yaml}"
