"""Guards: SQL timeouts and identifiers, assembly review and project scope,
toolset loading, annotations, and the MCP server's unknown-tool answer."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine

from sdc_agents.common.annotations import AnnotationStore, auto_annotate_introspection
from sdc_agents.common.config import SDCAgentsConfig
from sdc_agents.common.sql_guard import (
    apply_read_only_session,
    check_read_only_query,
    read_only_session_statements,
)
from sdc_agents.common.toolset_loader import _BUILTIN_TOOLSETS, ToolsetLoader
from sdc_agents.toolsets.assembly import AssemblyToolset
from sdc_agents.toolsets.introspect import IntrospectToolset
from sdc_agents.toolsets.mapping import TYPE_COMPATIBILITY

# --- SQL ------------------------------------------------------------------------


async def test_a_sqlite_query_is_interrupted_at_its_timeout(tmp_path):
    db = tmp_path / "s.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
    async with engine.begin() as conn:
        await conn.execute(sqlalchemy.text("CREATE TABLE t (x INTEGER)"))
    await engine.dispose()
    config = SDCAgentsConfig(
        cache={"root": str(tmp_path / ".sdc-cache")},
        audit={"path": str(tmp_path / "audit.jsonl")},
        output={"directory": str(tmp_path / "out")},
        datasources={
            "db": {
                "type": "sql",
                "connection_string": f"sqlite+aiosqlite:///{db}",
                "query_timeout_seconds": 1,
            }
        },
    )
    endless = (
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) "
        "SELECT count(*) AS c FROM n"
    )
    started = time.monotonic()
    with pytest.raises(sqlalchemy.exc.OperationalError, match="interrupt"):
        await IntrospectToolset(config=config).introspect_sql("db", endless)
    assert time.monotonic() - started < 10


@pytest.mark.parametrize(
    "query",
    [
        'SELECT U&"pg\\005fsleep"(2)',
        "SELECT u&\"\\0070g_read_file\"('/etc/hosts')",
        "SELECT U&\"dblin\\006b\"('host=h', 'SELECT 1')",
    ],
)
def test_unicode_escaped_identifiers_are_refused(query):
    with pytest.raises(PermissionError, match="Unicode-escaped"):
        check_read_only_query(query, "postgresql")


def test_unicode_string_literals_and_plain_names_still_pass():
    check_read_only_query("SELECT U&'caf\\00e9' AS s, \"U\" & 1 AS b FROM t", "postgresql")


def test_mariadb_gets_its_own_statement_timeout():
    assert read_only_session_statements("mariadb", 5) == [
        "SET SESSION TRANSACTION READ ONLY",
        "SET SESSION max_statement_time = 5",
    ]


async def test_a_mariadb_server_behind_a_mysql_url_gets_the_mariadb_timeout():
    seen = []

    class Conn:
        dialect = SimpleNamespace(name="mysql", is_mariadb=True)

        async def execute(self, stmt):
            seen.append(str(stmt))

    await apply_read_only_session(Conn(), 3)
    assert seen == ["SET SESSION TRANSACTION READ ONLY", "SET SESSION max_statement_time = 3"]


# --- annotations ----------------------------------------------------------------


def test_type_mismatch_annotations_store_no_source_values(tmp_path):
    store = AnnotationStore(tmp_path / "ann")
    auto_annotate_introspection(
        store,
        "src",
        {
            "columns": [
                {
                    "name": "weight_kg",
                    "data_type": "integer",
                    "sample_values": ["7", "8", "9", "not-a-number-xyz"],
                }
            ]
        },
    )
    stored = "".join(p.read_text() for p in (tmp_path / "ann").rglob("*") if p.is_file())
    assert "type_mismatch" in stored
    assert "not-a-number-xyz" not in stored


async def test_mongodb_field_type_is_the_most_common_one(tmp_path, monkeypatch):
    """The pick no longer depends on set iteration order (the hash seed)."""
    docs = [{"weight": 4}, {"weight": 5}, {"weight": 6}, {"weight": "heavy"}]

    class Cursor:
        def limit(self, n):
            return self

        async def to_list(self, length):
            return docs

    class Coll:
        def find(self):
            return Cursor()

        async def count_documents(self, _):
            return len(docs)

    class Db:
        def __getitem__(self, _):
            return Coll()

        async def command(self, *a, **kw):
            return {}

    class Client:
        def __init__(self, *a, **kw):
            pass

        def __getitem__(self, _):
            return Db()

        def close(self):
            pass

    import motor.motor_asyncio

    monkeypatch.setattr(motor.motor_asyncio, "AsyncIOMotorClient", Client)
    config = SDCAgentsConfig(
        cache={"root": str(tmp_path / ".sdc-cache")},
        audit={"path": str(tmp_path / "audit.jsonl")},
        output={"directory": str(tmp_path / "out")},
        datasources={
            "m": {
                "type": "mongodb",
                "connection_string": "mongodb://localhost/x",
                "database": "x",
                "collection": "c",
            }
        },
    )
    result = await IntrospectToolset(config=config).introspect_mongodb("m")
    (col,) = [c for c in result["columns"] if c["name"] == "weight"]
    assert col["metadata"]["bson_type"] == "int"


# --- assembly review gate and project scope -------------------------------------


def _assembly(tmp_path, modeler: dict, calls: list) -> AssemblyToolset:
    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/v1/auth/modeler/":
            return httpx.Response(200, json=modeler)
        if request.url.path == "/api/v1/wallet/":
            return httpx.Response(200, json={"balance": "1.00"})
        if request.url.path == "/api/v1/dmgen/assemble/":
            return httpx.Response(200, json={"ct_id": "dm1", "title": "Order"})
        return httpx.Response(404)

    config = SDCAgentsConfig(
        sdcstudio={"base_url": "https://sdcstudio.test", "api_key": "k-test"},
        cache={"root": str(tmp_path / ".sdc-cache")},
        audit={"path": str(tmp_path / "audit.jsonl")},
        output={"directory": str(tmp_path / "out")},
        assembly={"review_before_publish": True},
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://sdcstudio.test"
    )
    return AssemblyToolset(config=config, http_client=client)


PRIVATE = {"project_ct_id": "p1", "project_name": "Mine", "project_is_public": False}


@pytest.mark.parametrize(
    "tree, contextual",
    [
        (
            {"label": "Order", "components": [{"ct_id": "reuse01"}]},
            {"attestation": {"label": "Signer", "data_type": "XdString"}},
        ),
        (
            {"label": "Order", "components": [{"ct_id": "reuse01"}]},
            {"witnesses": [{"label": "Witness", "data_type": "XdString"}]},
        ),
        (
            {
                "label": "Order",
                "components": [
                    {
                        "ct_id": "reuse01",
                        "components": [{"label": "Inner", "data_type": "XdString"}],
                    }
                ],
            },
            None,
        ),
        (
            {
                "label": "Order",
                "clusters": [
                    {
                        "label": "C",
                        "clusters": [
                            {
                                "label": "D",
                                "components": [{"label": "Deep", "data_type": "XdCount"}],
                            }
                        ],
                    }
                ],
            },
            None,
        ),
    ],
)
async def test_every_new_component_goes_to_review(tmp_path, tree, contextual):
    calls: list = []
    toolset = _assembly(tmp_path, PRIVATE, calls)
    result = await toolset.assemble_model("Order", "d", tree, contextual)
    assert result["mode"] == "pending_review"
    assert result["summary"]["mint_count"] == 1
    assert ("POST", "/api/v1/dmgen/assemble/") not in calls


async def test_submit_checks_the_project_again(tmp_path):
    calls: list = []
    modeler = dict(PRIVATE)
    toolset = _assembly(tmp_path, modeler, calls)
    tree = {"label": "Order", "components": [{"label": "New", "data_type": "XdString"}]}
    pending = await toolset.assemble_model("Order", "d", tree)
    manifest_path = Path(pending["manifest_path"])
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "approved"
    manifest_path.write_text(json.dumps(manifest))

    modeler["project_is_public"] = True  # visibility changed after approval
    with pytest.raises(ValueError, match="public"):
        await toolset.submit_approved_assembly(manifest["name"])
    assert ("POST", "/api/v1/dmgen/assemble/") not in calls


async def test_a_missing_visibility_field_is_not_reported_as_private(tmp_path):
    toolset = _assembly(tmp_path, {"project_ct_id": "p1", "name": "M"}, [])
    result = await toolset.verify_project_scope()
    assert result["status"] == "unverified"
    assert result["is_public"] is None and "not verified" in result["warning"]


async def test_an_explicit_private_project_is_verified(tmp_path):
    result = await _assembly(tmp_path, PRIVATE, []).verify_project_scope()
    assert result["status"] == "verified_private"


# SDCStudio's modeler response as it now reads (project_name and project_is_public
# from the default project's own row; both null without a default project).
_MODELER_RESPONSE = {
    "ct_id": "m1",
    "name": "M",
    "email": "m@example.com",
    "project_ct_id": "p1",
    "project_name": "Default project",
    "prj_filter": True,
    "projects": [{"ct_id": "p1", "name": "Default project"}],
}


@pytest.mark.parametrize(
    "is_public, status",
    [(False, "verified_private"), (None, "unverified")],
    ids=["private", "null"],
)
async def test_the_current_modeler_response_shape(tmp_path, is_public, status):
    data = dict(_MODELER_RESPONSE, project_is_public=is_public)
    result = await _assembly(tmp_path, data, []).verify_project_scope()
    assert result["status"] == status
    assert result["project_name"] == "Default project"
    assert ("warning" in result) is (is_public is None)


async def test_the_current_modeler_response_shape_public_stops(tmp_path):
    data = dict(_MODELER_RESPONSE, project_is_public=True)
    with pytest.raises(ValueError, match="is public"):
        await _assembly(tmp_path, data, []).verify_project_scope()


# --- toolset loading ------------------------------------------------------------


def _loader(tmp_path) -> ToolsetLoader:
    return ToolsetLoader(SDCAgentsConfig(cache={"root": str(tmp_path / ".sdc-cache")}))


def _registered(name="sdc-toolset-notion", **changes) -> dict:
    manifest = json.loads(json.dumps(_BUILTIN_TOOLSETS[name]))
    for key, value in changes.items():
        if key.startswith("security."):
            manifest["security"][key.split(".", 1)[1]] = value
        else:
            manifest[key] = value
    return manifest


@pytest.mark.parametrize(
    "manifest",
    [
        _registered(module="json", toolset_class="JSONDecoder"),
        _registered(module="sdc_agents.toolsets.not_registered"),
        _registered(**{"security.datasource_types": ["airtable"]}),
        _registered(**{"security.network_access": False}),
        _registered(**{"security.network_hosts": ["elsewhere.example"]}),
        _registered(**{"security.audit_compliant": False}),
        _registered(name="sdc-toolset-sheets", toolset_class="NotionIntrospectToolset"),
        dict(_registered(), name="some-other-toolset"),
    ],
)
def test_only_registered_toolsets_load_exactly_as_registered(tmp_path, manifest):
    loader = _loader(tmp_path)
    assert loader.validate_manifest(manifest)["valid"] is False
    with pytest.raises(ValueError):
        loader.load_toolset(manifest)


@pytest.mark.parametrize("name", sorted(_BUILTIN_TOOLSETS))
def test_registered_manifests_validate(tmp_path, name):
    assert _loader(tmp_path).validate_manifest(_registered(name)) == {"valid": True, "errors": []}


# --- mapping --------------------------------------------------------------------


def test_array_columns_offer_all_eight_list_types():
    assert TYPE_COMPATIBILITY["array"] == {
        "XdStringList",
        "XdTokenList",
        "XdIntegerList",
        "XdNonNegativeIntegerList",
        "XdPositiveIntegerList",
        "XdDecimalList",
        "XdDoubleList",
        "XdBooleanList",
    }
    assert {"XdDouble", "XdFloat"} <= TYPE_COMPATIBILITY["decimal"]
