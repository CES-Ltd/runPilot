"""Tests for security module."""

import pytest

from runpilot.config.schema import Role, SecurityConfig, TagConfig
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB, User
from runpilot.security.rbac import (
    Permission,
    check_permission,
)
from runpilot.security.write_guard import WriteGuard


@pytest.fixture()
def auth_db(tmp_path):
    db = AuthDB(tmp_path / "auth.db", session_ttl_s=3600)
    db.connect()
    yield db
    db.close()


@pytest.fixture()
def audit_log(tmp_path):
    log = AuditLog(tmp_path / "audit.db")
    log.connect()
    yield log
    log.close()


def test_create_and_authenticate(auth_db):
    auth_db.create_user("alice", "password12345", Role.engineer)
    user = auth_db.authenticate("alice", "password12345")
    assert user is not None
    assert user.username == "alice"
    assert user.role == Role.engineer


def test_bad_password_returns_none(auth_db):
    auth_db.create_user("bob", "correct12345!", Role.viewer)
    assert auth_db.authenticate("bob", "wrong") is None


def test_unknown_user_returns_none(auth_db):
    assert auth_db.authenticate("ghost", "nope") is None


def test_session_create_and_validate(auth_db):
    user = auth_db.create_user("carol", "pass12345678", Role.operator)
    token = auth_db.create_session(user.id)
    assert len(token) > 20
    validated = auth_db.validate_session(token)
    assert validated is not None
    assert validated.username == "carol"


def test_session_expire(auth_db):
    user = auth_db.create_user("dave", "pass12345678", Role.viewer)
    token = auth_db.create_session(user.id)
    auth_db.expire_session(token)
    assert auth_db.validate_session(token) is None


def test_init_default_admin(auth_db):
    pw = auth_db.init_default_admin()
    assert pw is not None
    admin = auth_db.authenticate("admin", pw)
    assert admin is not None
    assert admin.role == Role.admin
    assert auth_db.init_default_admin() is None


def test_password_too_short_rejected(auth_db):
    with pytest.raises(ValueError, match="at least 12"):
        auth_db.create_user("short", "abc", Role.viewer)


def test_list_and_delete_users(auth_db):
    auth_db.create_user("u1", "password12345", Role.viewer)
    auth_db.create_user("u2", "password12345", Role.operator)
    users = auth_db.list_users()
    assert len(users) == 2
    auth_db.delete_user(users[0].id)
    assert len(auth_db.list_users()) == 1


def test_rbac_viewer_limited():
    viewer = User(id=1, username="v", role=Role.viewer, created_at="")
    assert check_permission(viewer, Permission.view_dashboard)
    assert check_permission(viewer, Permission.view_data)
    assert not check_permission(viewer, Permission.modify_config)
    assert not check_permission(viewer, Permission.plc_write)
    assert not check_permission(viewer, Permission.manage_users)


def test_rbac_admin_all():
    admin = User(id=2, username="a", role=Role.admin, created_at="")
    for perm in Permission:
        assert check_permission(admin, perm)


def test_rbac_engineer_no_plc_write():
    eng = User(id=3, username="e", role=Role.engineer, created_at="")
    assert check_permission(eng, Permission.modify_config)
    assert not check_permission(eng, Permission.plc_write)


def test_audit_log_append_and_query(audit_log):
    audit_log.log_event(1, "config_change", "devices.yaml",
                        details={"key": "value"})
    audit_log.log_event(2, "alarm_ack", "alarm-001")
    entries = audit_log.query()
    assert len(entries) == 2
    entries_by_user = audit_log.query(user_id=1)
    assert len(entries_by_user) == 1
    assert entries_by_user[0].action == "config_change"


def test_audit_log_before_after(audit_log):
    audit_log.log_event(
        1, "update", "tag-x",
        before={"value": 10}, after={"value": 20},
    )
    entry = audit_log.query()[0]
    assert entry.before_state == {"value": 10}
    assert entry.after_state == {"value": 20}


def test_write_guard_denied_when_disabled(audit_log):
    cfg = SecurityConfig(plc_write_enabled=False)
    guard = WriteGuard(cfg, audit_log)
    admin = User(id=1, username="a", role=Role.admin, created_at="")
    tag = TagConfig(name="t", address="40001", writable=True)
    assert guard.check_write(admin, tag, "t") is False


def test_write_guard_denied_for_viewer(audit_log):
    cfg = SecurityConfig(plc_write_enabled=True)
    guard = WriteGuard(cfg, audit_log)
    viewer = User(id=1, username="v", role=Role.viewer, created_at="")
    tag = TagConfig(name="t", address="40001", writable=True)
    assert guard.check_write(viewer, tag, "t") is False


def test_write_guard_denied_non_writable(audit_log):
    cfg = SecurityConfig(plc_write_enabled=True)
    guard = WriteGuard(cfg, audit_log)
    admin = User(id=1, username="a", role=Role.admin, created_at="")
    tag = TagConfig(name="t", address="40001", writable=False)
    assert guard.check_write(admin, tag, "t") is False


def test_write_guard_allowed(audit_log):
    cfg = SecurityConfig(plc_write_enabled=True)
    guard = WriteGuard(cfg, audit_log)
    admin = User(id=1, username="a", role=Role.admin, created_at="")
    tag = TagConfig(name="t", address="40001", writable=True)
    assert guard.check_write(admin, tag, "t") is True


def test_write_guard_rate_limit(audit_log):
    cfg = SecurityConfig(plc_write_enabled=True, plc_write_rate_limit=3)
    guard = WriteGuard(cfg, audit_log)
    admin = User(id=1, username="a", role=Role.admin, created_at="")
    tag = TagConfig(name="t", address="40001", writable=True)
    assert guard.check_write(admin, tag, "t") is True
    assert guard.check_write(admin, tag, "t") is True
    assert guard.check_write(admin, tag, "t") is True
    assert guard.check_write(admin, tag, "t") is False


def test_write_guard_audits_attempts(audit_log):
    cfg = SecurityConfig(plc_write_enabled=True)
    guard = WriteGuard(cfg, audit_log)
    admin = User(id=1, username="a", role=Role.admin, created_at="")
    tag = TagConfig(name="t", address="40001", writable=True)
    guard.check_write(admin, tag, "motor_speed")
    entries = audit_log.query(action="plc_write_attempt")
    assert len(entries) == 1
    assert entries[0].target == "motor_speed"
