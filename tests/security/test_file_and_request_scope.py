"""Files stay inside their directories; request paths stay inside their routes."""

from __future__ import annotations

import json
import shutil
import zipfile
from io import BytesIO
from pathlib import Path

import httpx
import pytest

from sdc_agents.common.config import SDCAgentsConfig
from sdc_agents.toolsets.catalog import CatalogToolset
from sdc_agents.toolsets.distribution import DistributionToolset
from sdc_agents.toolsets.validation import ValidationToolset
from tests.fixtures.validation_responses import make_settle_response

pytestmark = pytest.mark.filterwarnings(
    "ignore:.*is deprecated and will be removed:DeprecationWarning"
)

SAMPLE = Path(__file__).resolve().parents[1] / "fixtures" / "sample_data"


def _config(tmp_path: Path, **extra) -> SDCAgentsConfig:
    (tmp_path / "out").mkdir(exist_ok=True)
    return SDCAgentsConfig(
        sdcstudio={"base_url": "https://sdcstudio.test", "api_key": "k-test"},
        cache={"root": str(tmp_path / ".sdc-cache")},
        audit={"path": str(tmp_path / "audit.jsonl")},
        output={"directory": str(tmp_path / "out")},
        **extra,
    )


# --- distribute_package: names from the package manifest -----------------------


def _package(manifest: dict, files: dict[str, bytes]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.parametrize(
    "ct_id, filename",
    [
        ("../../up_two", "fine.xml"),
        ("model", "../../outside.txt"),
        ("model", "/abs/outside.txt"),
    ],
)
async def test_manifest_names_cannot_leave_the_destination(tmp_path, ct_id, filename):
    dest_root = tmp_path / "deep" / "er" / "archive"
    config = _config(
        tmp_path,
        destinations={
            "archive": {
                "type": "filesystem",
                "path": str(dest_root) + "/{ct_id}/",
                "create_directories": True,
            }
        },
    )
    pkg = Path(config.output.directory) / "p.pkg.zip"
    pkg.write_bytes(
        _package(
            {
                "ct_id": ct_id,
                "instance_id": "inst1",
                "artifacts": [{"type": "xml", "filename": filename, "destination": "archive"}],
            },
            {filename: b"content"},
        )
    )
    result = await DistributionToolset(config=config).distribute_package(str(pkg))
    assert result["artifacts_distributed"] == 0
    assert result["results"][0]["status"] == "failed"
    written = [p for p in tmp_path.rglob("*") if p.is_file() and p.read_bytes() == b"content"]
    assert written == []


async def test_a_destination_whose_fixed_part_ends_inside_a_name_still_delivers(tmp_path):
    config = _config(
        tmp_path,
        destinations={
            "archive": {
                "type": "filesystem",
                "path": str(tmp_path / "store") + "/archive-{ct_id}/",
                "create_directories": True,
            }
        },
    )
    pkg = Path(config.output.directory) / "p.pkg.zip"
    pkg.write_bytes(
        _package(
            {
                "ct_id": "model",
                "instance_id": "inst1",
                "artifacts": [{"type": "xml", "filename": "r.xml", "destination": "archive"}],
            },
            {"r.xml": b"<r/>"},
        )
    )
    result = await DistributionToolset(config=config).distribute_package(str(pkg))
    assert result["artifacts_distributed"] == 1
    assert (tmp_path / "store" / "archive-model" / "r.xml").is_file()


async def test_a_well_formed_manifest_is_still_delivered(tmp_path):
    dest_root = tmp_path / "archive"
    config = _config(
        tmp_path,
        destinations={
            "archive": {
                "type": "filesystem",
                "path": str(dest_root) + "/{ct_id}/{instance_id}/",
                "create_directories": True,
            }
        },
    )
    pkg = Path(config.output.directory) / "p.pkg.zip"
    pkg.write_bytes(
        _package(
            {
                "ct_id": "model",
                "instance_id": "inst1",
                "artifacts": [{"type": "xml", "filename": "r.xml", "destination": "archive"}],
            },
            {"r.xml": b"<r/>"},
        )
    )
    result = await DistributionToolset(config=config).distribute_package(str(pkg))
    assert result["artifacts_distributed"] == 1
    assert (dest_root / "model" / "inst1" / "r.xml").read_bytes() == b"<r/>"


# --- download_package: output_dir ----------------------------------------------


def _zip_catalog(tmp_path: Path) -> CatalogToolset:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, content=b"PK\x05\x06" + b"\0" * 18, headers={"content-type": "application/zip"}
        )
    )
    client = httpx.AsyncClient(transport=transport, base_url="https://sdcstudio.test")
    return CatalogToolset(config=_config(tmp_path), http_client=client)


@pytest.mark.parametrize("where", ["ABS", "../sibling", "sub/../../sibling"])
async def test_download_package_refuses_a_directory_outside_the_output_directory(tmp_path, where):
    toolset = _zip_catalog(tmp_path)
    target = str(tmp_path / "beside" / "nested") if where == "ABS" else where
    with pytest.raises(PermissionError):
        await toolset.download_package("pkgmodel", output_dir=target)
    assert not list(tmp_path.rglob("pkgmodel.pkg.zip"))


async def test_download_package_accepts_a_subdirectory_of_the_output_directory(tmp_path):
    toolset = _zip_catalog(tmp_path)
    result = await toolset.download_package("pkgmodel", output_dir="packages")
    assert Path(result["package_path"]) == tmp_path / "out" / "packages" / "pkgmodel.pkg.zip"
    assert (await toolset.download_package("pkgmodel"))["package_path"] == str(
        tmp_path / "out" / "pkgmodel.pkg.zip"
    )


# --- catalog ids in request paths ----------------------------------------------


@pytest.mark.parametrize("tool", ["catalog_download_skeleton", "catalog_download_schema_rdf"])
@pytest.mark.parametrize("bad", ["../../billing/?q=", "../other", "a/b", ".."])
async def test_catalog_ids_are_checked_before_any_request(tmp_path, tool, bad):
    seen = []
    transport = httpx.MockTransport(lambda r: seen.append(str(r.url)) or httpx.Response(200))
    client = httpx.AsyncClient(transport=transport, base_url="https://sdcstudio.test")
    toolset = CatalogToolset(config=_config(tmp_path), http_client=client)
    with pytest.raises(PermissionError):
        await getattr(toolset, tool)(bad)
    assert seen == []


# --- validation: files written beside a record ---------------------------------


def _settling_toolset(config) -> ValidationToolset:
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=make_settle_response()))
    client = httpx.AsyncClient(transport=transport, base_url="https://sdcstudio.test")
    return ValidationToolset(config=config, http_client=client)


async def test_the_receipt_is_not_written_through_a_link_out_of_the_output_directory(tmp_path):
    config = _config(tmp_path)
    out = Path(config.output.directory)
    record = out / "order7.xml"
    shutil.copy(SAMPLE / "sdc4_test_instance_valid.xml", record)
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("unchanged")
    (out / "order7.receipt.json").symlink_to(elsewhere)

    result = await _settling_toolset(config).settle_instance(
        xml_path=str(record),
        target_state="released",
        condition={"c": 1},
        parties=["did:web:a.example", "did:web:b.example"],
    )
    assert elsewhere.read_text() == "unchanged"
    assert result["settled"] is True and result["receipt"]  # paid for: still returned
    assert result["receipt_path"] == "" and "outside" in result["receipt_write_error"]


async def test_recover_mode_keeps_its_report_when_the_recovered_file_is_a_link_out(tmp_path):
    config = _config(tmp_path)
    out = Path(config.output.directory)
    schema = Path(shutil.copy(SAMPLE / "sdc4_test_schema.xsd", out / "schema.xsd"))
    record = Path(shutil.copy(SAMPLE / "sdc4_test_instance_invalid.xml", out / "order7.xml"))
    elsewhere = tmp_path / "elsewhere.xml"
    elsewhere.write_text("unchanged")
    (out / "order7.recovered.xml").symlink_to(elsewhere)

    toolset = _settling_toolset(config)
    result = await toolset.validate_instance(str(record), schema_path=str(schema), mode="recover")
    assert elsewhere.read_text() == "unchanged"
    assert result["valid"] is False and result["errors"]
    assert result["recovered"] is False and "outside" in result["recovery_error"]


async def test_recover_mode_keeps_prefixed_xsi_type_resolvable(tmp_path):
    """The recovered file keeps the record's own prefixes, so it can be validated again."""
    config = _config(tmp_path)
    out = Path(config.output.directory)
    schema = Path(shutil.copy(SAMPLE / "sdc4_test_schema.xsd", out / "schema.xsd"))
    record = out / "pain.xml"
    record.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<q:root xmlns:q="urn:sdcvalidator:test:xsi-type" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        '  <q:item xsi:type="q:OrdinalType"><q:label>Pain</q:label>'
        "<q:ordinal>high</q:ordinal><q:symbol>H</q:symbol></q:item>\n"
        "</q:root>\n"
    )
    toolset = _settling_toolset(config)
    result = await toolset.validate_instance(str(record), schema_path=str(schema), mode="recover")
    assert result["valid"] is False and result["semantic_errors"] == 1
    assert result["recovered"] is True
    assert "recovered_validation_error" not in result
    recovered = Path(result["recovered_path"]).read_text()
    assert 'xsi:type="q:OrdinalType"' in recovered and "xmlns:q=" in recovered
