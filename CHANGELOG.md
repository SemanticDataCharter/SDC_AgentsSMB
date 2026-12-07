# Changelog

All notable changes to SDC Agents SMB will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

This project uses **SDC ecosystem versioning**: the MAJOR version represents the SDC generation (4.x.x = SDC4). MINOR versions add backward-compatible features. PATCH versions fix bugs and documentation. See [SDCRM VERSIONING.md](https://github.com/SemanticDataCharter/SDCRM/blob/main/docs/VERSIONING.md) for the full strategy.

---

## [4.1.0] - 2026-12-07

Brings in SDC Agents 4.5.0 to 4.6.1. Validation works again: it now runs locally. A minor
release because tools are removed and deprecated, the minimum google-adk moves from 1.x to
2.14.0, and SMB Agents are documented as design-time tools.

### Fixed
- **Validation called routes SDCStudio retired.** `validate_instance` and `validate_batch`
  posted to `/api/v1/vaas/validate/`, which no longer answers. Validation is now local:
  `sdcvalidator` checks a record against its model's published XSD 1.1 schema. The record's own
  `dm-<ct_id>` names the model; the schema is fetched once from
  `/api/v1/catalog/dm/<ct_id>/xsd/` into `.sdc-cache/schemas/` (`schema_path` overrides). Free,
  offline once cached, with errors in SDC4's two tiers (structural, semantic). `mode='recover'`
  writes `<name>.recovered.xml`. No API key is needed to validate.
- **Artifact downloads saved the production storage pointer instead of the file.** Production
  answers `{"download_url": ...}` for catalog artifacts. `catalog_download_schema_rdf` and
  `download_package` now follow it, without sending the API key to the storage host.
- **`select_contextual_components` left five of nine slots empty.** Each slot is now requested
  by the component type its field holds.
- A refused assembly (SDCStudio answers 409 for a retired component) is reported with the
  server's reason.
- `sdc-agents serve --mcp` writes its banner to stderr, so stdout carries only the MCP stream.

### Added
- **`settle_instance`** (Validation): settle one exchange on the Verifiable Settlement Layer
  (`POST /api/v1/vsl/settle`, 1,000 credits). The signed Settlement Receipt is written beside the
  record as `<name>.receipt.json`. Each call sends an Idempotency-Key (yours, or one generated per
  call and returned); retries after a timeout, a dropped connection, a 5xx or a 409 while the
  first attempt is running resend the same key and bytes, so a retry returns the first response.
- **`catalog_download_schema_xsd`** (Catalog): a published model's XSD, cached where the
  Validation toolset looks. Catalog has eight tools in SMB.
- Array columns map to the six list types (`TYPE_COMPATIBILITY["array"]`).
- Datasource settings `query_timeout_seconds` (default 30) and `read_only_role`.

### Changed
- **`introspect_sql` is read-only by construction.** The statement must parse as one `SELECT` or
  `WITH ... SELECT`. It runs on a read-only connection (SQLite `query_only`, read-only
  transactions on PostgreSQL and MySQL/MariaDB) with a statement timeout, and is always rolled
  back. `introspect_sql_schema` uses the same connection. Dialects with no session read-only
  setting (SQL Server, Snowflake, Databricks and others) are refused unless the datasource sets
  `read_only_role: true`. Some read-only queries are now refused, such as an unquoted identifier
  that is a write keyword (quote it).
- **The shared cache and the audit log hold structure only.** Introspection results written to
  `.sdc-cache/introspections/` and the audit log keep names, types, counts and constraints, with
  `sample_values` emptied. This covers the Notion, Sheets and Airtable plugins. The tool's return
  value still carries samples. `introspect_sql` logs the row count and column names at every log
  level.
- **Names are checked before they become paths.** Cache, annotation, mapping and generator names
  must be one path component, and the path must stay inside its directory; the generator writes
  only inside the output directory.
- Introspection reports constraint and validator lookups it could not make (primary keys, foreign
  keys, check constraints, a MongoDB validator) in a `warnings` list instead of skipping them
  silently; `list_destinations` reports the error class for an unreachable
  destination.
- **Documentation describes SMB Agents as design-time tools.** The README, agent instructions,
  example configuration, pipeline templates and architecture overview say so, with a "Not for
  operational ingest" note: live data becomes Governed Data Records in the application stack or
  Supabase kit SDCStudio generates from a published model. The example configuration keeps one
  destination, a development Fuseki triplestore.
- Bundled pipeline templates validate sample records and no longer call `distribute_batch` or
  pass `sign`/`package`. The OpenClaw plugin's tool metadata matches.
- Dependencies: `google-adk[mcp]>=2.14.0` (was `google-adk>=1.28.1`), `mcp<2`,
  `opentelemetry-api>=1.45.1`, `sdcvalidator>=4.5.3`, `sqlalchemy[asyncio]`, and security floors
  for `pymongo`, `urllib3`, `certifi`, `dnspython`, `joserfc` and `pyasn1`.

### Deprecated
- **`inspect_package`, `distribute_package` and `distribute_batch`** (Distribution). They route
  `.pkg.zip` artifact packages that only the retired validation service built. They still work on
  a package you have, raise a `DeprecationWarning` and add a `deprecated` notice to the result;
  a later release removes them. `bootstrap_triplestore` and `list_destinations` are unchanged.

### Removed
- `sign_instance`, and the `sign` and `package` options of the Validation tools. A Settlement
  Receipt is the signed artifact.

### Upgrading from 4.0.2
- Drop `sign`/`package` from any `validate_batch` call or schedule, and any `sign_instance` call.
- Set `read_only_role: true` on SQL datasources whose dialect has no session read-only setting.
- google-adk 2.14 or later is required.

## [4.0.2] - 2026-10-25

### Security
- Rebuilt with pip 26.2.2 pinned by hash in CI and the release job (the eMudhra/emSign CA compromise: pip before 26.2.2 trusts the compromised root through its vendored certifi). No change to the package.

## [4.0.0] - 2026-04-05

### Added

**Core (Phase 1)**
- 8 purpose-scoped ADK agents with MCP server mode
- Local LLM via Ollama (gemma4:26b default) through LiteLLM — no Google API key required
- SDCStudio SaaS backend for catalog, validation, and assembly APIs
- Introspect Agent: SQL, CSV, JSON, MongoDB (5 core tools + drift detection)
- Mapping Agent: column-to-component mapping with type compatibility scoring (3 tools)
- Generator Agent: XML instance production from mapped data (3 tools)
- Validation Agent: XSD 1.1 validation and signing via VaaS API (3 tools)
- Distribution Agent: artifact routing to Fuseki, Neo4j, REST, filesystem (5 tools)
- Knowledge Agent: context ingestion to ChromaDB vector store (3 tools)
- Catalog Agent: schema discovery, artifact download, wallet check, package download (7 tools)
- Assembly Agent: component discovery, hierarchy proposal, contextual components (7 tools)
- Append-only JSONL audit logging with automatic credential redaction
- YAML configuration with `${VAR}` environment variable substitution (fail-closed)

**Phase 1.5 — Private Project & Assembly Lifecycle**
- Private project enforcement (verify_project_scope pre-flight check)
- HITL review gate for billable minting operations (review_before_publish config)
- Hybrid polling for async assembly tasks (60s timeout, deferred to pending)
- submit_approved_assembly tool for post-review API submission
- download_package tool for data model artifact packages

**Phase 2 — Reach**
- Notification destinations: Slack webhook, Telegram bot, SMTP email
- CLI scheduler with cron-based pipeline automation (APScheduler)
- Pipeline runner for sequential tool execution with file-based handoff
- OpenClaw skill wrapper (Node.js bridge via MCP protocol, 9 tools)

**Phase 3 — Ecosystem**
- ToolsetHub plugin architecture with manifest validation and security scope enforcement
- 3 reference SMB datasource plugins: Notion, Google Sheets, Airtable
- Dynamic tool discovery — Introspect Agent loads available ToolsetHub plugins at runtime
- 7 bundled pipeline templates (healthcare-csv, financial-csv, json-api-ingest, drift-monitor, notion-crm, sheets-financial, airtable-inventory)
- Audit dashboard web UI (FastAPI, optional `[dashboard]` extra)

**Phase 4 — Differentiation**
- Schema drift detection (6 drift categories, auto-notification)
- Data annotations (agent auto-detection + user manual notes, persist across sessions)
- Cross-datasource lineage tracking (append-only JSONL, trace from artifact to source)
- Compliance report generation (JSON/Markdown/HTML from audit + lineage logs)

**Documentation & Infrastructure**
- Ecosystem documentation (Repository Guide, Architecture Overview)
- GitHub issue templates (bug report, feature request, ToolsetHub plugin request)
- Pull request template with security checklist
- Design documents (ClawFeatures competitive positioning, SDC_AGENTS_SMB_PRD)
