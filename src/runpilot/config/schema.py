"""Pydantic v2 config schema — central config spine for RunPilot."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

# ── Enums ──────────────────────────────────────────────────────────


class DriverType(str, Enum):
    opcua = "opcua"
    modbus_tcp = "modbus_tcp"
    modbus_rtu = "modbus_rtu"
    s7 = "s7"
    ethernet_ip = "ethernet_ip"
    melsec = "melsec"
    fins = "fins"
    mqtt = "mqtt"


# Default port per protocol; None = no sensible default exists
_DEFAULT_PORTS: dict[DriverType, int | None] = {
    DriverType.opcua: 4840,
    DriverType.modbus_tcp: 502,
    DriverType.modbus_rtu: None,  # host is a serial device path
    DriverType.s7: 102,
    DriverType.ethernet_ip: 44818,
    DriverType.melsec: None,  # MC-protocol port is assigned in GX Works
    DriverType.fins: 9600,
    DriverType.mqtt: 1883,
}


class ByteOrder(str, Enum):
    big = "big"
    little = "little"
    big_word_swap = "big_word_swap"
    little_word_swap = "little_word_swap"


class ConnectorType(str, Enum):
    mqtt = "mqtt"
    http_webhook = "http_webhook"
    kafka = "kafka"
    azure_eventhub = "azure_eventhub"
    kinesis = "kinesis"
    s3 = "s3"
    azure_iot_hub = "azure_iot_hub"
    gcp_pubsub = "gcp_pubsub"
    timescale = "timescale"
    influxdb = "influxdb"
    sparkplug_b = "sparkplug_b"


class LLMProvider(str, Enum):
    ollama = "ollama"
    openai = "openai"
    anthropic = "anthropic"
    litellm = "litellm"


class LogLevel(str, Enum):
    debug = "DEBUG"
    info = "INFO"
    warning = "WARNING"
    error = "ERROR"


class Role(str, Enum):
    viewer = "viewer"
    operator = "operator"
    engineer = "engineer"
    admin = "admin"


# ── Tag / device config ───────────────────────────────────────────


class TagConfig(BaseModel):
    name: str
    address: str
    data_type: str = "float32"
    poll_interval_ms: int = Field(default=1000, ge=100)
    deadband: float | None = None
    deadband_percent: float | None = None
    scale_factor: float = 1.0
    scale_offset: float = 0.0
    unit: str = ""
    writable: bool = False


class PollGroup(BaseModel):
    name: str
    interval_ms: int = Field(default=1000, ge=100)
    tags: list[TagConfig]


class DeviceConfig(BaseModel):
    id: str
    name: str
    driver: DriverType
    host: str
    port: int | None = Field(default=None, ge=1, le=65535)
    enabled: bool = True
    byte_order: ByteOrder = ByteOrder.big
    poll_groups: list[PollGroup] = Field(default_factory=list)
    opcua_security_policy: str | None = None
    opcua_certificate: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def default_port(self) -> DeviceConfig:
        if self.port is None:
            self.port = _DEFAULT_PORTS.get(self.driver)
        if self.port is None and self.driver == DriverType.melsec:
            raise ValueError(
                "melsec has no default port — set the port configured in GX Works"
            )
        return self


# ── Connector config ──────────────────────────────────────────────


class MQTTConnectorConfig(BaseModel):
    broker: str = "localhost"
    port: int = 1883
    topic_template: str = "runpilot/{device_id}/{tag_name}"
    qos: int = Field(default=1, ge=0, le=2)
    username: str | None = None
    password: SecretStr | None = None
    tls: bool = False
    # mutual-TLS client certs — this is all AWS IoT Core needs:
    # broker: <prefix>-ats.iot.<region>.amazonaws.com, port 8883,
    # tls: true + the three paths below.
    tls_cert: str | None = None
    tls_key: str | None = None
    tls_ca: str | None = None

    @model_validator(mode="after")
    def cert_pair_required(self) -> MQTTConnectorConfig:
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ValueError("tls_cert and tls_key must both be set, or neither")
        return self


class HTTPConnectorConfig(BaseModel):
    url: str
    method: str = "POST"
    headers: dict[str, str] = Field(default_factory=dict)
    batch_size: int = 100
    timeout_s: float = 10.0


class KafkaConnectorConfig(BaseModel):
    bootstrap_servers: str = "localhost:9092"
    topic: str = "runpilot-telemetry"
    # SASL_SSL + PLAIN also covers Azure Event Hubs' Kafka endpoint and
    # most managed Kafka (Confluent, MSK, Redpanda)
    security_protocol: str = "PLAINTEXT"
    sasl_mechanism: str | None = None
    sasl_username: str | None = None
    sasl_password: SecretStr | None = None


class EventHubConnectorConfig(BaseModel):
    connection_string: SecretStr
    event_hub: str


class KinesisConnectorConfig(BaseModel):
    stream_name: str
    region: str = "us-east-1"
    partition_key_field: str = "tag_id"
    # AWS credentials come from the standard boto3 chain (env/instance role)


class AzureIoTHubConnectorConfig(BaseModel):
    hostname: str  # <hub>.azure-devices.net
    device_id: str
    shared_access_key: SecretStr  # device SAS key
    token_ttl_s: int = 3600


class GCPPubSubConnectorConfig(BaseModel):
    project: str
    topic: str
    # credentials via GOOGLE_APPLICATION_CREDENTIALS / workload identity
    ordering_key_field: str | None = None


class S3ConnectorConfig(BaseModel):
    bucket: str
    prefix: str = "runpilot/"
    region: str = "us-east-1"
    max_batch_rows: int = 5000  # rows per gzipped JSONL object
    # endpoint_url covers MinIO / R2 / any S3-compatible store
    endpoint_url: str | None = None


class TimescaleConnectorConfig(BaseModel):
    dsn: SecretStr  # postgres://user:pass@host:5432/db
    table: str = "runpilot_readings"


class InfluxDBConnectorConfig(BaseModel):
    url: str = "http://localhost:8086"
    org: str
    bucket: str
    token_env: str = Field(
        default="INFLUXDB_TOKEN",
        description="Env var NAME holding the API token — never the token",
    )
    measurement: str = "runpilot"


class SparkplugConnectorConfig(BaseModel):
    broker: str = "localhost"
    port: int = 1883
    group_id: str = "runpilot"
    node_id: str = "edge-1"
    username: str | None = None
    password: SecretStr | None = None
    tls: bool = False


class ConnectorConfig(BaseModel):
    id: str
    type: ConnectorType
    enabled: bool = True
    buffer_size: int = 10000
    mqtt: MQTTConnectorConfig | None = None
    http: HTTPConnectorConfig | None = None
    kafka: KafkaConnectorConfig | None = None
    eventhub: EventHubConnectorConfig | None = None
    kinesis: KinesisConnectorConfig | None = None
    azure_iot: AzureIoTHubConnectorConfig | None = None
    pubsub: GCPPubSubConnectorConfig | None = None
    s3: S3ConnectorConfig | None = None
    timescale: TimescaleConnectorConfig | None = None
    influx: InfluxDBConnectorConfig | None = None
    sparkplug: SparkplugConnectorConfig | None = None

    @model_validator(mode="after")
    def sub_config_matches_type(self) -> ConnectorConfig:
        mapping = {
            ConnectorType.mqtt: ("mqtt", self.mqtt),
            ConnectorType.http_webhook: ("http", self.http),
            ConnectorType.kafka: ("kafka", self.kafka),
            ConnectorType.azure_eventhub: ("eventhub", self.eventhub),
            ConnectorType.kinesis: ("kinesis", self.kinesis),
            ConnectorType.azure_iot_hub: ("azure_iot", self.azure_iot),
            ConnectorType.gcp_pubsub: ("pubsub", self.pubsub),
            ConnectorType.s3: ("s3", self.s3),
            ConnectorType.timescale: ("timescale", self.timescale),
            ConnectorType.influxdb: ("influx", self.influx),
            ConnectorType.sparkplug_b: ("sparkplug", self.sparkplug),
        }
        if self.type in mapping and mapping[self.type][1] is None:
            raise ValueError(
                f"Connector type={self.type.value} "
                f"requires a {mapping[self.type][0]} config block"
            )
        return self


# ── Workflow config ───────────────────────────────────────────────


class WorkflowTransformConfig(BaseModel):
    id: str
    type: str
    params: dict[str, Any] = Field(default_factory=dict)
    inputs: list[str] = Field(default_factory=list)


class WorkflowConfig(BaseModel):
    id: str
    name: str
    enabled: bool = True
    sources: list[str] = Field(default_factory=list)
    transforms: list[WorkflowTransformConfig] = Field(default_factory=list)
    destinations: list[str] = Field(default_factory=list)
    error_policy: str = "skip_and_log"


# ── Code repository (reusable custom-code modules + notebooks) ─────


class CodeCell(BaseModel):
    id: str
    source: str = ""
    cell_type: Literal["code", "markdown"] = "code"


class CodeModule(BaseModel):
    """A reusable custom-code module. `code` is the deployable transform
    body (used by python_code nodes via the module dropdown); `cells` is
    the notebook scratchpad for developing and testing it."""

    id: str
    name: str
    description: str = ""
    code: str = ""
    cells: list[CodeCell] = Field(default_factory=list)
    updated_at: str | None = None


# ── Dashboard config ──────────────────────────────────────────────


class DashboardTile(BaseModel):
    id: str
    type: Literal["value", "sparkline", "gauge", "alarm_list", "kpi_card"]
    title: str = ""
    tag: str | None = None        # "device_id.tag_name" for live/history tiles
    asset_id: str | None = None   # kpi_card / alarm_list scope
    kpi: str | None = None        # kpi_card metric name (e.g. "oee")
    params: dict[str, Any] = Field(default_factory=dict)
    layout: dict[str, int] = Field(
        default_factory=lambda: {"x": 0, "y": 0, "w": 3, "h": 2}
    )


class DashboardConfig(BaseModel):
    id: str
    name: str
    tiles: list[DashboardTile] = Field(default_factory=list)


# ── AI config ─────────────────────────────────────────────────────


class LLMProviderEndpoint(BaseModel):
    """One LLM API endpoint — any vendor speaking a known API style.

    api_style picks the wire dialect; base_url points it anywhere:
    anthropic-style covers Anthropic + MiniMax (api.minimax.io/anthropic);
    openai-style covers OpenAI, Azure Foundry serverless, Groq, DeepSeek,
    vLLM, LM Studio; azure covers Azure OpenAI deployments; ollama is local.
    """

    id: str
    api_style: Literal["anthropic", "openai", "azure", "ollama", "litellm"]
    model: str
    base_url: str | None = None
    api_key_env: str | None = Field(
        default=None, description="Env var NAME holding the key — never the key"
    )
    # UI-added providers store their key here (SecretStr: masked in every
    # model_dump/export; the store layer serializes it explicitly)
    api_key: SecretStr | None = None
    api_version: str | None = None  # azure deployments
    temperature: float | None = None
    max_tokens: int | None = None
    timeout_s: float | None = None
    extra_headers: dict[str, str] = Field(default_factory=dict)


class LLMConfig(BaseModel):
    # Legacy single-provider fields — still supported; synthesized into
    # providers/chain when providers is empty.
    provider: LLMProvider = LLMProvider.litellm
    model: str = "phi3:mini"
    temperature: float = 0.1
    max_tokens: int = 512
    timeout_s: float = 30.0
    fallback_to_cloud: bool = True
    cloud_provider: LLMProvider | None = None
    cloud_model: str | None = None

    # Generic multi-provider config: ordered fallback chain of endpoints.
    providers: list[LLMProviderEndpoint] = Field(default_factory=list)
    chain: list[str] = Field(
        default_factory=list,
        description="Provider ids in fallback order (default: providers order)",
    )

    @model_validator(mode="after")
    def _synthesize_and_validate(self) -> LLMConfig:
        if not self.providers:
            eps = [LLMProviderEndpoint(
                id="local", api_style=self.provider.value, model=self.model,
            )]
            chain = ["local"]
            if self.cloud_provider and self.cloud_model:
                eps.append(LLMProviderEndpoint(
                    id="cloud",
                    api_style=self.cloud_provider.value,
                    model=self.cloud_model,
                ))
                if self.fallback_to_cloud:
                    chain.append("cloud")
            self.providers = eps
            self.chain = chain
        ids = [p.id for p in self.providers]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate LLM provider ids")
        if not self.chain:
            self.chain = ids
        unknown = [c for c in self.chain if c not in ids]
        if unknown:
            raise ValueError(f"LLM chain references unknown providers: {unknown}")
        return self


class EmbeddingConfig(BaseModel):
    model_name: str = "all-MiniLM-L6-v2"
    dimensions: int = 384
    batch_size: int = 32


class AnomalyConfig(BaseModel):
    zscore_threshold: float = 3.0
    iqr_multiplier: float = 1.5
    rate_of_change_threshold: float | None = None
    isolation_forest_enabled: bool = False
    isolation_forest_interval_s: int = 300


class AgentConfig(BaseModel):
    enabled: bool = True
    cloud_first: bool = True  # tool-calling chain order (cloud → local → rules)
    max_tool_iterations: int = 25  # generous; cloud models rarely need many
    max_history_messages: int = 12
    max_tool_result_chars: int = 4000
    pending_action_ttl_s: int = 300
    proactive_advisories: bool = False
    advisory_cooldown_s: int = 600


class AIConfig(BaseModel):
    enabled: bool = True
    llm: LLMConfig = Field(default_factory=LLMConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    anomaly: AnomalyConfig = Field(default_factory=AnomalyConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    vector_db_path: str = "data/lancedb"
    knowledge_dir: str = "knowledge/"
    idle_unload_s: int = 300


# ── Security config ──────────────────────────────────────────────


class SecurityConfig(BaseModel):
    auth_enabled: bool = True
    session_ttl_s: int = 3600
    tls_cert: str | None = None
    tls_key: str | None = None

    @model_validator(mode="after")
    def tls_pair_required(self) -> SecurityConfig:
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ValueError("tls_cert and tls_key must both be set, or neither")
        return self
    audit_log_path: str = "data/audit.db"
    plc_write_enabled: bool = False
    plc_write_from_workflows: bool = Field(
        default=False,
        description="Allow deployed workflows to write PLC tags "
                    "(plc:{device}.{tag} destinations)",
    )
    plc_write_rate_limit: int = Field(
        default=5, description="Max writes/min/tag"
    )
    custom_code_enabled: bool = Field(
        default=True,
        description="Allow python_code workflow nodes (RestrictedPython "
                    "sandbox; deploys still require manage_workflows)",
    )


# ── Cloud sync config ────────────────────────────────────────────


class SyncConfig(BaseModel):
    enabled: bool = False
    transport: str = "mqtt"
    broker: str = ""
    port: int = 8883
    tls: bool = True
    sync_interval_s: int = 60
    queue_max_bytes: int = 1_073_741_824  # 1GB
    bandwidth_budget_bytes_hr: int = 2_097_152  # 2MB/hr


# ── UNS + alarm-ops config ───────────────────────────────────────


class UNSConfig(BaseModel):
    """Unified-namespace publisher: republishes asset-bound readings to a
    connector as enterprise/site/area/line/equipment/tag topics."""

    enabled: bool = False
    connector_id: str = ""
    prefix: str = ""  # optional topic prefix, e.g. "acme/plant1"
    flush_interval_s: float = 1.0


class EscalationPolicy(BaseModel):
    after_min: int = 15
    severities: list[str] = Field(default_factory=lambda: ["high", "critical"])
    bump_to: str = "critical"
    notify_connector: str | None = None


class AlarmsConfig(BaseModel):
    auto_clear_batches: int = Field(
        default=3, description="in-range batches before auto-clear (hysteresis)"
    )
    flood_rate_cap_per_min: int = 6
    escalation: EscalationPolicy | None = None


# ── Pipeline config ──────────────────────────────────────────────


class PipelineConfig(BaseModel):
    nats_url: str = "nats://localhost:4222"
    batch_window_s: float = 1.0
    aggregate_windows: list[str] = Field(default_factory=lambda: ["1m", "5m", "1h"])


# ── Logging config ───────────────────────────────────────────────


class LoggingConfig(BaseModel):
    level: LogLevel = LogLevel.info
    format: str = "json"
    file: str | None = None


# ── Top-level config ─────────────────────────────────────────────


class RunPilotConfig(BaseModel):
    """Root config — everything validated at startup."""

    devices: list[DeviceConfig] = Field(default_factory=list)
    connectors: list[ConnectorConfig] = Field(default_factory=list)
    workflows: list[WorkflowConfig] = Field(default_factory=list)
    dashboards: list[DashboardConfig] = Field(default_factory=list)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    sync: SyncConfig = Field(default_factory=SyncConfig)
    uns: UNSConfig = Field(default_factory=lambda: UNSConfig())
    alarms: AlarmsConfig = Field(default_factory=lambda: AlarmsConfig())
    logging: LoggingConfig = Field(default_factory=LoggingConfig)

    @field_validator("devices")
    @classmethod
    def unique_device_ids(cls, v: list[DeviceConfig]) -> list[DeviceConfig]:
        ids = [d.id for d in v]
        dupes = [i for i in ids if ids.count(i) > 1]
        if dupes:
            raise ValueError(f"Duplicate device ids: {set(dupes)}")
        return v

    @field_validator("connectors")
    @classmethod
    def unique_connector_ids(cls, v: list[ConnectorConfig]) -> list[ConnectorConfig]:
        ids = [c.id for c in v]
        dupes = [i for i in ids if ids.count(i) > 1]
        if dupes:
            raise ValueError(f"Duplicate connector ids: {set(dupes)}")
        return v

    @field_validator("workflows")
    @classmethod
    def unique_workflow_ids(cls, v: list[WorkflowConfig]) -> list[WorkflowConfig]:
        ids = [w.id for w in v]
        dupes = [i for i in ids if ids.count(i) > 1]
        if dupes:
            raise ValueError(f"Duplicate workflow ids: {set(dupes)}")
        return v

    @field_validator("dashboards")
    @classmethod
    def unique_dashboard_ids(
        cls, v: list[DashboardConfig]
    ) -> list[DashboardConfig]:
        ids = [d.id for d in v]
        dupes = [i for i in ids if ids.count(i) > 1]
        if dupes:
            raise ValueError(f"Duplicate dashboard ids: {set(dupes)}")
        return v


def load_config(path: str | Path) -> RunPilotConfig:
    """Load and validate config from YAML file."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with open(path) as f:
        raw = yaml.safe_load(f)
    if raw is None:
        raw = {}
    return RunPilotConfig.model_validate(raw)
