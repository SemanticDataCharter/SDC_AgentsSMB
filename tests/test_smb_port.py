"""Tests for the SMB-only parts of the SDC Agents 4.5.0-4.6.1 port.

Upstream's tests cover the shared toolsets. These cover what only SMB has:
the ToolsetHub introspection plugins, the catalog's download_package tool,
the annotation store, the bundled pipeline templates and the Validation
toolset's lineage and notification hooks.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

import httpx
import pytest
import yaml

from sdc_agents.common.annotations import AnnotationStore
from sdc_agents.common.config import SDCAgentsConfig
from sdc_agents.toolsets import notion_introspect
from sdc_agents.toolsets.catalog import CatalogToolset
from sdc_agents.toolsets.validation import ValidationToolset

SAMPLE = Path(__file__).resolve().parent / "fixtures" / "sample_data"
SECRET = "test-secret-key"


@pytest.fixture
def config(tmp_path: Path) -> SDCAgentsConfig:
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    return SDCAgentsConfig(
        sdcstudio={"base_url": "https://sdcstudio.test.local", "api_key": SECRET},
        cache={"root": str(tmp_path / ".sdc-cache")},
        audit={"path": str(tmp_path / ".sdc-cache" / "audit.jsonl"), "log_level": "verbose"},
        output={"directory": str(output_dir)},
        datasources={
            "crm": {"type": "notion", "notion_token": "secret_x", "notion_database_id": "db1"}
        },
    )


# --- ToolsetHub plugins: the shared cache holds structure only ---


class _FakeNotion:
    def __init__(self, auth: str):
        self.databases = self

    def retrieve(self, database_id: str) -> dict:
        return {
            "title": [{"plain_text": "Clients"}],
            "properties": {"Name": {"id": "t", "type": "title", "title": {}}},
        }

    def query(self, database_id: str, page_size: int) -> dict:
        return {
            "results": [
                {"properties": {"Name": {"title": [{"plain_text": "Ada Lovelace"}]}}},
                {"properties": {"Name": {"title": [{"plain_text": "Grace Hopper"}]}}},
            ]
        }


async def test_notion_values_stay_out_of_cache_and_audit(config, monkeypatch):
    monkeypatch.setattr(notion_introspect, "NotionClient", _FakeNotion)
    toolset = notion_introspect.NotionIntrospectToolset(config=config)

    result = await toolset.introspect_notion("crm")

    # The caller still gets the samples...
    assert "Ada Lovelace" in json.dumps(result)
    # ...but nothing under the shared cache tree holds them.
    for path in Path(config.cache.root).rglob("*"):
        if path.is_file():
            assert "Ada Lovelace" not in path.read_text(), path
    cached = json.loads((Path(config.cache.root) / "introspections" / "crm.json").read_text())
    assert cached["columns"][0]["sample_values"] == []


# --- Catalog download_package ---


async def test_download_package_never_sends_the_api_key_to_storage(config):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "sdcstudio.test.local":
            return httpx.Response(
                200,
                json={"download_url": "https://storage.test.local/pkg.zip", "storage": "gcs"},
            )
        return httpx.Response(200, content=b"PK\x03\x04zip")

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://sdcstudio.test.local",
        headers={"Authorization": f"Token {SECRET}"},
    )
    toolset = CatalogToolset(config=config, http_client=client)

    result = await toolset.download_package("abcdefghijklmnopqrstuvwx")

    assert Path(result["package_path"]).read_bytes() == b"PK\x03\x04zip"
    storage = [r for r in seen if r.url.host == "storage.test.local"]
    assert storage and "authorization" not in storage[0].headers


@pytest.mark.parametrize("bad", ["../escape", "a/b", "..", "c:x"])
async def test_download_package_refuses_a_path_like_id(config, bad):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(500)),
        base_url="https://sdcstudio.test.local",
    )
    toolset = CatalogToolset(config=config, http_client=client)
    with pytest.raises(PermissionError):
        await toolset.download_package(bad)


@pytest.mark.parametrize("bad", ["../escape", "a/b"])
async def test_download_schema_xsd_refuses_a_path_like_id(config, bad):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(500)),
        base_url="https://sdcstudio.test.local",
    )
    toolset = CatalogToolset(config=config, http_client=client)
    with pytest.raises(PermissionError):
        await toolset.catalog_download_schema_xsd(bad)


# --- Annotation store ---


@pytest.mark.parametrize("bad", ["../escape", "a/b", "..", ""])
def test_annotation_store_refuses_a_path_like_datasource_name(tmp_path, bad):
    store = AnnotationStore(tmp_path / ".sdc-cache")
    with pytest.raises(PermissionError):
        store.add(bad, "col", "note", "text", source="user")


# --- Bundled pipeline templates ---


def test_templates_use_only_current_validation_arguments():
    files = [
        f for f in resources.files("sdc_agents.templates").iterdir() if f.name.endswith(".yaml")
    ]
    assert files
    for f in files:
        template = yaml.safe_load(f.read_text())
        for step in template.get("steps", []):
            assert step["tool"] not in {"sign_instance", "distribute_batch", "distribute_package"}
            if step["tool"] == "validate_batch":
                assert not set(step.get("args") or {}) - {"xml_dir", "schema_path", "mode"}


# --- Validation: lineage and notifications kept from SMB ---


async def test_validate_instance_logs_lineage(config):
    out = Path(config.output.directory)
    schema = out / "schema.xsd"
    schema.write_text((SAMPLE / "sdc4_test_schema.xsd").read_text())
    xml = out / "record_0.xml"
    xml.write_text((SAMPLE / "sdc4_test_instance_valid.xml").read_text())
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(500)),
        base_url="https://sdcstudio.test.local",
    )
    toolset = ValidationToolset(config=config, http_client=client)

    result = await toolset.validate_instance(str(xml), schema_path=str(schema))

    assert result["valid"] is True
    lineage = [
        json.loads(line)
        for line in (Path(config.cache.root) / "lineage.jsonl").read_text().splitlines()
    ]
    assert lineage[-1]["tool"] == "validate_instance"
    assert str(xml) in lineage[-1]["input_artifacts"]


async def test_validation_toolset_has_no_sign_tool(config):
    toolset = ValidationToolset(config=config)
    names = {t.name for t in await toolset.get_tools()}
    assert names == {"validate_instance", "settle_instance", "validate_batch"}
    await toolset.close()


# --- Drift detection still works on a structure-only cache ---


async def test_drift_detection_on_a_structure_only_cache(tmp_path):
    from sdc_agents.toolsets.introspect import IntrospectToolset

    csv_path = tmp_path / "people.csv"
    csv_path.write_text("name,email\nAda,ada@example.com\nGrace,grace@example.com\n")
    cfg = SDCAgentsConfig(
        cache={"root": str(tmp_path / ".sdc-cache")},
        audit={"path": str(tmp_path / ".sdc-cache" / "audit.jsonl")},
        datasources={"people": {"type": "csv", "path": str(csv_path)}},
    )
    toolset = IntrospectToolset(config=cfg)

    baseline = await toolset.detect_schema_drift("people")
    assert baseline["drift_detected"] is False
    unchanged = await toolset.detect_schema_drift("people")
    assert unchanged["drift_detected"] is False

    csv_path.write_text("name,email,phone\nAda,ada@example.com,1\nGrace,grace@example.com,2\n")
    changed = await toolset.detect_schema_drift("people")
    assert changed["drift_detected"] is True
    assert "phone" in json.dumps(changed["added_columns"])

    cache_text = (tmp_path / ".sdc-cache" / "introspections" / "people.json").read_text()
    assert "ada@example.com" not in cache_text
