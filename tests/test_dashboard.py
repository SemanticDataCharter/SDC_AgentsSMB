"""Audit dashboard: local requests only; logged values are escaped in the page."""

from __future__ import annotations

import time

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from sdc_agents import dashboard  # noqa: E402
from sdc_agents.common.audit import AuditLogger  # noqa: E402


@pytest.fixture
def audit_file(tmp_path, monkeypatch):
    audit = AuditLogger(tmp_path / "audit.jsonl")
    audit.log(
        agent="catalog", tool="t", inputs={"q": "x"}, outputs={}, start_time=time.monotonic()
    )
    monkeypatch.setattr(dashboard, "_audit_path", str(audit.path))
    return audit


@pytest.mark.parametrize("base", ["http://127.0.0.1:8080", "http://localhost", "http://[::1]:9"])
def test_local_requests_are_answered(audit_file, base):
    client = TestClient(dashboard.app, base_url=base)
    resp = client.get("/api/export")
    assert resp.status_code == 200 and resp.json()["count"] == 1


def test_a_request_for_another_host_name_is_refused(audit_file):
    client = TestClient(dashboard.app, base_url="http://elsewhere.example")
    assert client.get("/api/export").status_code == 403


def test_a_cross_site_origin_is_refused(audit_file):
    client = TestClient(dashboard.app, base_url="http://127.0.0.1:8080")
    resp = client.get("/api/records", headers={"Origin": "http://elsewhere.example"})
    assert resp.status_code == 403
    same = client.get("/api/records", headers={"Origin": "http://localhost:8080"})
    assert same.status_code == 200


def test_the_page_escapes_every_logged_value():
    page = dashboard._DASHBOARD_HTML
    assert "function esc(" in page
    for raw in ("${agent}</span>", "${r.tool || '?'}", "${inputs}</td>", "${ts}</td>"):
        assert raw not in page
    assert "${esc(inputs)}" in page and "${esc(r.tool || '?')}" in page
