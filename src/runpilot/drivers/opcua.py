"""OPC-UA driver — asyncua, subscriptions primary, polling fallback."""

from __future__ import annotations

import itertools
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import asyncua
from asyncua import ua

from runpilot.config.schema import DeviceConfig, TagConfig
from runpilot.drivers.base import (
    ConnectionState,
    DriverCapabilities,
    Quality,
    TagReading,
)

_seq = itertools.count(1)
_STALE_FACTOR = 5


def _maybe_generate_cert(cert_dir: Path) -> tuple[Path, Path] | None:
    """Generate a self-signed cert if cryptography is available.

    Returns (cert_path, key_path) or None if cryptography is not installed.
    """
    cert_path = cert_dir / "runpilot_cert.pem"
    key_path = cert_dir / "runpilot_key.pem"
    if cert_path.exists() and key_path.exists():
        return cert_path, key_path
    try:
        import datetime as dt

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "runpilot")])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(dt.datetime.now(dt.timezone.utc))
            .not_valid_after(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3650))
            .sign(key, hashes.SHA256())
        )
        cert_dir.mkdir(parents=True, exist_ok=True)
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        os.chmod(key_path, 0o600)
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return cert_path, key_path
    except ImportError:
        return None


class _SubHandler:
    """asyncua subscription callback — populates the driver value cache."""

    def __init__(
        self, cache: dict[str, Any], addr_map: dict[str, str], device_id: str
    ) -> None:
        self._cache = cache
        self._addr_map = addr_map  # nodeid_str → tag_id
        self._device_id = device_id

    async def datachange_notification(
        self, node: asyncua.Node, val: Any, data: Any
    ) -> None:
        nid = node.nodeid.to_string()
        tag_id = self._addr_map.get(nid)
        if tag_id is None:
            return
        try:
            status = data.monitored_item.Value.StatusCode
            quality = Quality.GOOD if status.is_good() else Quality.BAD
        except AttributeError:
            quality = Quality.GOOD
        self._cache[tag_id] = (val, quality, datetime.now(timezone.utc))


class OpcUaDriver:
    def __init__(self, config: DeviceConfig) -> None:
        self._config = config
        self._client: asyncua.Client | None = None
        self._state = ConnectionState.INIT
        self._tags: dict[str, TagConfig] = {
            t.name: t for g in config.poll_groups for t in g.tags
        }
        # cache: tag_id → (raw_value, quality, timestamp)
        self._cache: dict[str, tuple[Any, Quality, datetime]] = {}
        self._subscription: Any = None
        self._sub_active = False
        self._addr_map: dict[str, str] = {}  # nodeid_str → tag_id

    @property
    def device_id(self) -> str:
        return self._config.id

    @property
    def state(self) -> ConnectionState:
        return self._state

    def _build_client(self) -> asyncua.Client:
        url = f"opc.tcp://{self._config.host}:{self._config.port}"
        client = asyncua.Client(url=url)

        policy = self._config.opcua_security_policy
        if not policy:
            return client

        cert_src = self._config.opcua_certificate
        if cert_src:
            cert_path = Path(cert_src)
            key_path = cert_path.with_suffix("").with_suffix(".key.pem")
        else:
            # Auto-generate self-signed cert into cwd/certs/
            pair = _maybe_generate_cert(Path("certs"))
            if pair:
                cert_path, key_path = pair
            else:
                return client  # no crypto — fall back to no security

        if cert_path.exists() and key_path.exists():
            client.set_security_string(f"{policy},SignAndEncrypt,{cert_path},{key_path}")
        return client

    async def connect(self) -> None:
        self._state = ConnectionState.CONNECTING
        try:
            self._client = self._build_client()
            await self._client.connect()
            self._state = ConnectionState.CONNECTED
            await self._setup_subscriptions()
        except Exception:
            self._state = ConnectionState.DISCONNECTED
            raise

    async def _setup_subscriptions(self) -> None:
        if not self._client:
            return
        try:
            nodes: list[asyncua.Node] = []
            self._addr_map.clear()
            for tag_id, tag in self._tags.items():
                node = self._client.get_node(tag.address)
                self._addr_map[node.nodeid.to_string()] = tag_id
                nodes.append(node)
            handler = _SubHandler(self._cache, self._addr_map, self.device_id)  # type: ignore[arg-type]
            sub = await self._client.create_subscription(500, handler)
            await sub.subscribe_data_change(nodes)
            self._subscription = sub
            self._sub_active = True
        except Exception as exc:
            import structlog
            structlog.get_logger().warning(
                "opcua.subscription_failed",
                device_id=self.device_id,
                reason=str(exc),
                fallback="polling",
            )
            self._sub_active = False
            self._subscription = None

    async def disconnect(self) -> None:
        if self._subscription:
            try:
                await self._subscription.delete()
            except Exception:
                pass
            self._subscription = None
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None
        self._state = ConnectionState.DISCONNECTED
        self._sub_active = False

    async def read_tags(self, tag_ids: list[str]) -> list[TagReading]:
        if self._state != ConnectionState.CONNECTED or not self._client:
            return [self._bad(tid) for tid in tag_ids]
        if self._sub_active:
            return [self._from_cache(tid) for tid in tag_ids]
        return await self._poll_tags(tag_ids)

    def _from_cache(self, tag_id: str) -> TagReading:
        entry = self._cache.get(tag_id)
        if entry is None:
            return self._bad(tag_id)

        raw, quality, ts = entry
        tag = self._tags.get(tag_id)
        if tag is None:
            return self._bad(tag_id)

        age_s = (datetime.now(timezone.utc) - ts).total_seconds()
        min_ms = min(
            (
                g.interval_ms
                for g in self._config.poll_groups
                if any(t.name == tag_id for t in g.tags)
            ),
            default=1000,
        )
        if age_s > (min_ms / 1000) * _STALE_FACTOR:
            quality = Quality.UNCERTAIN

        value = (
            raw * tag.scale_factor + tag.scale_offset
            if isinstance(raw, (int, float))
            else raw
        )
        return TagReading.now(
            tag_id=tag_id,
            value=value,
            raw_value=raw,
            quality=quality,
            unit=tag.unit,
            data_type=tag.data_type,
            device_id=self.device_id,
            sequence=next(_seq),
        )

    async def _poll_tags(self, tag_ids: list[str]) -> list[TagReading]:
        results: list[TagReading] = []
        assert self._client is not None
        for tag_id in tag_ids:
            tag = self._tags.get(tag_id)
            if not tag:
                results.append(self._bad(tag_id))
                continue
            try:
                node = self._client.get_node(tag.address)
                dv = await node.read_data_value()
                raw = dv.Value.Value
                quality = Quality.GOOD if dv.StatusCode.is_good() else Quality.BAD
                value = (
                    raw * tag.scale_factor + tag.scale_offset
                    if isinstance(raw, (int, float))
                    else raw
                )
                results.append(
                    TagReading.now(
                        tag_id=tag_id,
                        value=value,
                        raw_value=raw,
                        quality=quality,
                        unit=tag.unit,
                        data_type=tag.data_type,
                        device_id=self.device_id,
                        sequence=next(_seq),
                    )
                )
            except Exception:
                results.append(self._bad(tag_id))
        return results

    def _bad(self, tag_id: str) -> TagReading:
        tag = self._tags.get(tag_id)
        return TagReading.now(
            tag_id=tag_id,
            value=None,
            raw_value=None,
            quality=Quality.BAD,
            unit=tag.unit if tag else "",
            data_type=tag.data_type if tag else "unknown",
            device_id=self.device_id,
            sequence=next(_seq),
        )

    async def write_tag(self, tag_id: str, value: Any) -> None:
        if not self._config.extra.get("write_enabled"):
            raise PermissionError("Write not enabled for this device")
        tag = self._tags.get(tag_id)
        if not tag or not tag.writable:
            raise ValueError(f"Tag {tag_id!r} not writable")
        if not self._client:
            raise ConnectionError("Not connected")
        node = self._client.get_node(tag.address)
        await node.write_value(ua.DataValue(ua.Variant(value)))

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None:
        raise NotImplementedError(
            "Use connect() — OPC-UA subscriptions are set up automatically"
        )

    async def health_check(self) -> bool:
        if not self._client or self._state != ConnectionState.CONNECTED:
            return False
        try:
            await self._client.get_namespace_array()
            return True
        except Exception:
            return False

    async def browse(
        self, max_nodes: int = 500, max_depth: int = 4
    ) -> list[dict[str, str]]:
        """Walk the Objects folder collecting Variable nodes as tag
        candidates: [{address, name}]."""
        if not self._client or self._state != ConnectionState.CONNECTED:
            raise ConnectionError("not connected")
        out: list[dict[str, str]] = []

        async def walk(node: Any, depth: int) -> None:
            if depth > max_depth or len(out) >= max_nodes:
                return
            for child in await node.get_children():
                if len(out) >= max_nodes:
                    return
                try:
                    cls = await child.read_node_class()
                    name = (await child.read_browse_name()).Name
                    if cls == ua.NodeClass.Variable:
                        out.append({
                            "address": child.nodeid.to_string(),
                            "name": name,
                        })
                    elif cls == ua.NodeClass.Object:
                        await walk(child, depth + 1)
                except Exception:  # noqa: S112 — skip unreadable nodes
                    continue

        await walk(self._client.get_objects_node(), 0)
        return out

    def get_capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            supports_subscription=True,
            supports_write=True,
            supports_browse=True,
            max_concurrent_reads=16,
            protocols=["opcua"],
        )
