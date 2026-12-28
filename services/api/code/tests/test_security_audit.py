"""Tests for structured security audit logging and redaction."""

from __future__ import annotations

import json
import logging
from decimal import Decimal

from aiorg import backoffice, db
from aiorg.backoffice_auth import BackofficeStaffContext
from aiorg.security_audit import LOG_GROUP, SECURITY_AUDIT_LOGGER_NAME, emit_security_audit
from aiorg.uuid7 import uuid7


class TestSecurityAudit:
    def test_module_constants(self) -> None:
        assert SECURITY_AUDIT_LOGGER_NAME == "aiorg.security_audit"
        assert LOG_GROUP == "aiorg-prod-security-audit"

    def test_emit_security_audit_json_shape(self, caplog) -> None:
        caplog.set_level(logging.INFO, logger=SECURITY_AUDIT_LOGGER_NAME)
        tenant_id = uuid7()
        record = emit_security_audit(
            "auth.tenant_resolved",
            tenant_id=tenant_id,
            actor_id="auth0|actor",
            ip_address="203.0.113.10",
            outcome="success",
            detail={"slug": "acme"},
        )
        assert record["log_group"] == LOG_GROUP
        assert record["event_type"] == "auth.tenant_resolved"
        assert record["tenant_id"] == str(tenant_id)
        assert record["actor_id"] == "auth0|actor"
        assert record["ip_address"] == "203.0.113.10"
        assert record["outcome"] == "success"
        assert record["detail"] == {"slug": "acme"}
        assert caplog.records
        payload = json.loads(caplog.records[-1].message)
        assert payload["log_group"] == LOG_GROUP
        assert payload["event_type"] == "auth.tenant_resolved"

    def test_emit_security_audit_redacts_sensitive_keys(self) -> None:
        detail = {
            "password": "p@ss",
            "client_secret": "cs",
            "api_key": "ak",
            "authorization": "Bearer abc",
            "nested": {"access_token": "tok", "safe_note": "ok"},
            "token_balance": Decimal("100"),
            "default_starter_tokens": Decimal("1000000"),
            "token_scope": "read:things",
        }
        record = emit_security_audit("test.redaction", detail=detail)
        redacted = record["detail"]
        assert redacted["password"] == "[REDACTED]"
        assert redacted["client_secret"] == "[REDACTED]"
        assert redacted["api_key"] == "[REDACTED]"
        assert redacted["authorization"] == "[REDACTED]"
        assert redacted["nested"]["access_token"] == "[REDACTED]"
        assert redacted["nested"]["safe_note"] == "ok"
        assert redacted["token_balance"] == Decimal("100")
        assert redacted["default_starter_tokens"] == Decimal("1000000")
        assert redacted["token_scope"] == "read:things"

    def test_backoffice_record_audit_event_emits_single_security_audit_line(
        self, caplog
    ) -> None:
        caplog.set_level(logging.INFO, logger=SECURITY_AUDIT_LOGGER_NAME)
        caplog.clear()
        staff = BackofficeStaffContext(
            email="brooks@ceptionlabs.ai",
            display_name="Brooks",
            role="admin",
            ip_address="127.0.0.1",
            request_id="req-single-emit",
        )
        with db.connect() as conn:
            backoffice.record_audit_event(
                conn,
                staff=staff,
                action="test.single_emit",
                reason="verify single audit emission",
                before_state={},
                after_state={"ok": True},
            )
            conn.rollback()
        audit_records = [
            r for r in caplog.records if r.name == SECURITY_AUDIT_LOGGER_NAME
        ]
        assert len(audit_records) == 1
        payload = json.loads(audit_records[0].message)
        assert payload["event_type"] == "backoffice.test.single_emit"
        assert payload["detail"]["action"] == "test.single_emit"
