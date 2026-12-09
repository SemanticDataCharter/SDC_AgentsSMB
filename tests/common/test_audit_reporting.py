"""Audit logging, notifications and compliance reporting: what reaches the log,
what stays out of it, and what the report counts."""

from __future__ import annotations

import json
import stat
import time
from pathlib import Path

import httpx
import pytest

from sdc_agents.common.audit import AuditLogger
from sdc_agents.common.compliance import ComplianceReporter
from sdc_agents.common.config import SDCAgentsConfig
from sdc_agents.common.notify import Notifier
from tests.conftest import read_audit_records

FAKE_BOT_TOKEN = "987654:fake-bot-token-for-tests"
FAKE_HOOK = "https://hooks.slack.com/services/TFAKE/BFAKE/fakewebhooksecret"


# --- redaction ------------------------------------------------------------------


def test_credentials_under_other_key_names_and_in_values_are_redacted(tmp_audit):
    tmp_audit.log(
        agent="t",
        tool="t",
        inputs={
            "dsn": "postgresql://reader:pw-in-dsn@db/x",
            "url": "https://someone:pw-in-url@example.test/path",
            "auth": "plain-auth-value",
            "headers": {"Authorization": "Bearer abcdefghijklmnop"},
            "credentials": {"user": "u", "pass": "pw-in-credentials"},
            "passwd": "pw-in-passwd",
            "webhook_url": FAKE_HOOK,
            "pair": ("ok", {"password": "pw-in-tuple"}),
            "note": "sent with Token 4f9a2c7e1b3d5f6a8c0e",
            "prose": "Token validation uses Basic authentication",
        },
        outputs={},
        start_time=time.monotonic(),
    )
    text = tmp_audit.path.read_text()
    for leaked in (
        "pw-in-dsn",
        "pw-in-url",
        "plain-auth-value",
        "abcdefghijklmnop",
        "pw-in-credentials",
        "pw-in-passwd",
        "fakewebhooksecret",
        "pw-in-tuple",
        "4f9a2c7e1b3d5f6a8c0e",
    ):
        assert leaked not in text, leaked
    (record,) = read_audit_records(tmp_audit)
    assert record["inputs"]["url"].endswith("@example.test/path")
    assert record["inputs"]["prose"] == "Token validation uses Basic authentication"


def test_the_audit_file_is_private_to_its_owner(tmp_path):
    audit = AuditLogger(tmp_path / "audit.jsonl")
    audit.log(agent="t", tool="t", inputs={}, outputs={}, start_time=time.monotonic())
    assert stat.S_IMODE(audit.path.stat().st_mode) == 0o600


def test_standard_level_keeps_outcomes(tmp_path):
    audit = AuditLogger(tmp_path / "audit.jsonl", log_level="standard")
    audit.log(
        agent="validation",
        tool="validate_instance",
        inputs={},
        outputs={"valid": True, "errors": [], "schema": {"path": "x"}},
        start_time=time.monotonic(),
    )
    (record,) = read_audit_records(audit)
    assert record["outputs"]["valid"] is True
    assert record["outputs"]["_keys"] == ["valid", "errors", "schema"]
    assert "schema" not in record["outputs"]


# --- failed calls ---------------------------------------------------------------


async def test_a_call_that_raises_is_logged_and_still_raises(tmp_path):
    from sdc_agents.common.audit import audited

    class _Toolset:
        def __init__(self, audit):
            self._audit = audit

        @audited("demo")
        async def lookup(self, name: str, options: dict | None = None) -> dict:
            if name == "missing":
                raise KeyError("Unknown datasource 'missing'")
            return {"ok": True}

    audit = AuditLogger(tmp_path / "audit.jsonl")
    toolset = _Toolset(audit)
    with pytest.raises(KeyError):
        await toolset.lookup("missing", options={"rows": [1, 2, 3]})
    (record,) = read_audit_records(audit)
    assert (record["agent"], record["tool"]) == ("demo", "lookup")
    assert record["inputs"]["name"] == "missing"
    assert record["inputs"]["options"] == {"_type": "dict", "_keys": ["rows"]}
    assert record["outputs"]["status"] == "error"
    assert record["outputs"]["error_type"] == "KeyError"


async def test_refused_tool_calls_reach_the_log(tmp_path):
    """A write query, an unknown datasource and a database error each leave a record."""
    import sqlite3

    from sdc_agents.toolsets.introspect import IntrospectToolset

    db = tmp_path / "d.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE items (qty INTEGER)")
    config = SDCAgentsConfig(
        cache={"root": str(tmp_path / ".sdc-cache")},
        audit={"path": str(tmp_path / "audit.jsonl")},
        output={"directory": str(tmp_path / "out")},
        datasources={"shop": {"type": "sql", "connection_string": f"sqlite+aiosqlite:///{db}"}},
    )
    toolset = IntrospectToolset(config=config)
    await toolset.introspect_sql("shop", "SELECT qty FROM items")
    for ds, query, exc in (
        ("shop", "UPDATE items SET qty = 0", PermissionError),
        ("missing_ds", "SELECT qty FROM items", KeyError),
        ("shop", "SELECT not_a_column FROM items", Exception),
    ):
        with pytest.raises(exc):
            await toolset.introspect_sql(ds, query)
    records = read_audit_records(toolset._audit)
    assert [r["outputs"].get("status") for r in records] == [None, "error", "error", "error"]
    assert records[1]["outputs"]["error_type"] == "PermissionError"


# --- notifications --------------------------------------------------------------


@pytest.mark.parametrize("level", ["standard", "verbose"])
async def test_a_failed_notification_names_no_secret(tmp_path, monkeypatch, level):
    config = SDCAgentsConfig(
        audit={"path": str(tmp_path / "audit.jsonl"), "log_level": level},
        notifications={
            "tg": {"type": "telegram", "bot_token": FAKE_BOT_TOKEN, "chat_id": "1"},
            "sl": {"type": "slack_webhook", "webhook_url": FAKE_HOOK},
        },
    )
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(401))
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda *a, **kw: real_client(*a, transport=transport, **kw)
    )
    results = await Notifier(config).send("evt", "summary", {"agent": "a", "tool": "t"})
    assert [r["status"] for r in results] == ["failed", "failed"]
    assert all(r["error"] == "HTTP 401" for r in results)
    everything = json.dumps(results) + Path(config.audit.path).read_text()
    assert "fake-bot-token" not in everything
    assert "fakewebhooksecret" not in everything


async def test_a_transport_failure_names_no_secret(tmp_path, monkeypatch):
    config = SDCAgentsConfig(
        audit={"path": str(tmp_path / "audit.jsonl"), "log_level": "verbose"},
        notifications={"tg": {"type": "telegram", "bot_token": FAKE_BOT_TOKEN, "chat_id": "1"}},
    )

    def refuse(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(refuse)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda *a, **kw: real_client(*a, transport=transport, **kw)
    )
    (result,) = await Notifier(config).send("evt", "s", {})
    assert result["error"] == "ConnectError"
    assert "fake-bot-token" not in Path(config.audit.path).read_text()


# --- compliance report ----------------------------------------------------------


def _report(audit: AuditLogger, **kwargs) -> dict:
    return json.loads(
        ComplianceReporter(audit.path, audit.path.parent / "lineage.jsonl").generate(**kwargs)
    )


def test_report_counts_failures_and_passes_at_the_default_level(tmp_path):
    audit = AuditLogger(tmp_path / "audit.jsonl")  # standard, the default
    t = time.monotonic()
    audit.log(
        agent="scheduler",
        tool="run_job",
        inputs={},
        outputs={"status": "failed", "errors": ["step 2"]},
        start_time=t,
    )
    audit.log(
        agent="validation",
        tool="validate_instance",
        inputs={},
        outputs={"valid": True, "errors": []},
        start_time=t,
    )
    audit.log(
        agent="validation",
        tool="validate_batch",
        inputs={},
        outputs={"count": 3, "results": [], "failed": 0},
        start_time=t,
    )
    report = _report(audit)
    assert report["summary"]["total_errors"] == 1
    assert len(report["errors"]) == 1
    assert report["validation"] == {"total": 2, "passed": 2, "failed": 0, "pass_rate": 100.0}


def test_report_counts_lines_it_cannot_read(tmp_path):
    audit = AuditLogger(tmp_path / "audit.jsonl")
    audit.log(agent="a", tool="t", inputs={}, outputs={}, start_time=time.monotonic())
    with audit.path.open("a") as f:
        f.write("not json\n")
    assert _report(audit)["summary"]["unparseable_audit_lines"] == 1


def test_html_report_escapes_logged_values(tmp_path):
    audit = AuditLogger(tmp_path / "audit.jsonl")
    audit.log(
        agent="introspect",
        tool="introspect_csv",
        inputs={"datasource_name": "<script>alert(1)</script>"},
        outputs={},
        start_time=time.monotonic(),
    )
    html = ComplianceReporter(audit.path, tmp_path / "lineage.jsonl").generate(
        output_format="html"
    )
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
