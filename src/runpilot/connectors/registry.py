"""Connector registry — maps ConnectorType to lazily-imported classes."""

from __future__ import annotations

import importlib

from runpilot.config.schema import ConnectorConfig, ConnectorType
from runpilot.connectors.base import OutputConnector

# ConnectorType -> (module, class_name, sub_config_attr, pip_hint)
CONNECTOR_REGISTRY: dict[ConnectorType, tuple[str, str, str, str]] = {
    ConnectorType.mqtt: (
        "runpilot.connectors.mqtt", "MQTTConnector", "mqtt", "aiomqtt",
    ),
    ConnectorType.http_webhook: (
        "runpilot.connectors.http", "HTTPConnector", "http", "httpx",
    ),
    ConnectorType.kafka: (
        "runpilot.connectors.kafka", "KafkaConnector", "kafka", "aiokafka",
    ),
    ConnectorType.azure_eventhub: (
        "runpilot.connectors.azure_eventhub", "EventHubConnector",
        "eventhub", "azure-eventhub",
    ),
    ConnectorType.kinesis: (
        "runpilot.connectors.kinesis", "KinesisConnector", "kinesis", "boto3",
    ),
    # AWS IoT Core = the MQTT connector + x509 (tls_cert/tls_key/tls_ca)
    ConnectorType.azure_iot_hub: (
        "runpilot.connectors.azure_iot_hub", "AzureIoTHubConnector",
        "azure_iot", "aiomqtt",
    ),
    ConnectorType.gcp_pubsub: (
        "runpilot.connectors.gcp_pubsub", "GCPPubSubConnector",
        "pubsub", "google-cloud-pubsub",
    ),
    ConnectorType.s3: (
        "runpilot.connectors.s3", "S3Connector", "s3", "boto3",
    ),
    ConnectorType.timescale: (
        "runpilot.connectors.timescale", "TimescaleConnector",
        "timescale", "asyncpg",
    ),
    ConnectorType.influxdb: (
        "runpilot.connectors.influxdb", "InfluxDBConnector",
        "influx", "influxdb-client",
    ),
    ConnectorType.sparkplug_b: (
        "runpilot.connectors.sparkplug", "SparkplugConnector",
        "sparkplug", "aiomqtt",
    ),
}


def make_connector(cfg: ConnectorConfig) -> OutputConnector:
    entry = CONNECTOR_REGISTRY.get(cfg.type)
    if entry is None:
        raise NotImplementedError(f"Connector not implemented: {cfg.type}")
    module, cls, attr, hint = entry
    try:
        mod = importlib.import_module(module)
    except ImportError as exc:
        raise RuntimeError(
            f"Connector '{cfg.type.value}' needs a missing dependency "
            f"({exc.name}). Install with: pip install '{hint}' "
            f"(or runpilot[streams])"
        ) from exc
    return getattr(mod, cls)(cfg.id, getattr(cfg, attr))
