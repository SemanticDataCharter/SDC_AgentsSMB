# Changelog

All notable changes to SDC Agents SMB will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

This project uses **SDC ecosystem versioning**: the MAJOR version represents the SDC generation (4.x.x = SDC4). MINOR versions add backward-compatible features. PATCH versions fix bugs and documentation. See [SDCRM VERSIONING.md](https://github.com/SemanticDataCharter/SDCRM/blob/main/docs/VERSIONING.md) for the full strategy.

---

## [4.2.1] - 2026-12-19

The last release. SDC Agents SMB is retired and its repository archived; use
[SDC Agents](https://github.com/SemanticDataCharter/SDC_Agents) 4.10.0 or later, which runs the
same toolsets with a local model (`sdc-agents run` with Ollama or another OpenAI-compatible
endpoint) or under any MCP client.

### Changed
- The README and the package description say the project is retired and point to SDC Agents.
  The package classifier is now `Development Status :: 7 - Inactive`.
- The README's setup says which kind of SDCStudio API key to make.
- GitHub Actions in CI, Docker and release workflows are updated to current versions.

## [4.2.0] - 2026-12-09

The Generator tags values that do not conform to the model with an ExceptionalValue, and a set
of fixes to escaping, file and request scope, the audit log, SQL timeouts and the OpenClaw
bridge. A minor release because some tool results gain fields, some inputs are refused that were
accepted, and the minimum sdcvalidator moves to 4.7.0.

### Added
- **Exceptional Values on generation.** When the model's XSD is cached
  (`.sdc-cache/schemas/dm-<ct_id>.xsd`, from `catalog_download_schema_xsd`), `generate_instance`,
  `generate_batch` and `generate_preview` validate each instance with `sdcvalidator`. A value
  that does not conform is kept and tagged with an ExceptionalValue beside it, as
  `sdcvalidator`'s recover mode does: at most one per component, and one already in the record is
  kept. Results carry `conformance_status` (`valid`, `tagged`, `untagged_errors`,
  `structural_errors`, `not_checked`), `exceptional_values` (path, code, name, reason, inserted)
  and the full `conformance` report; `generate_batch` reports rows per status and every tagged
  row. The audit log records the status, the count and each tagged value's path and code at every
  log level (reasons, which can quote the value, at `verbose` only). Without a cached XSD the
  status is `not_checked` and the result says how to get one; the Generator stays offline.
- Failed and refused tool calls are written to the audit log, with `status: "error"`, the
  exception class and a message with credentials redacted. Their inputs are logged by shape
  (scalars kept, containers counted).
- The compliance report counts audit lines it cannot parse (`unparseable_audit_lines`).

### Fixed
- **Generated XML could be malformed.** Source values were placed into the skeleton unescaped,
  so `<`, `&` or markup in a value broke the instance or added elements, and the file was written
  anyway. Values are now XML-escaped, substituted in one pass (a value that contains placeholder
  text is not substituted again, and removing an unfilled optional element no longer acts on value
  text), and every instance is parsed before it is returned or written. An instance that does not
  parse, or that carries a DOCTYPE, is refused and nothing is written.
- **Notification failures returned the request URL.** A failed Telegram or Slack send reported
  the exception text, which names the full URL with the bot token or webhook secret, in the
  result and, at `verbose`, in the audit log. Failures now report the HTTP status or the error
  class, with any configured secret removed.
- **The compliance report miscounted at the default log level.** At `standard` the logger kept
  only the keys of a dict output, so `status` and `valid` never reached the report: failures were
  not counted and valid validations counted as failed. Outcome fields (`status`, `valid`,
  `failed`, `count`, `error`, ...) are now kept at `standard`, and `validate_batch` counts as
  passed when no record failed.
- **Audit redaction looked at key names only.** Values under `dsn`, `auth`, `Authorization`,
  `credentials`, `passwd`, `webhook_url` and similar keys are redacted, tuples are walked, and
  credentials inside string values (a password in a URL, an `Authorization` value, a Telegram bot
  path, a Slack webhook path) are replaced wherever they appear.
- **`distribute_package` (deprecated) wrote where the manifest said.** The manifest's `ct_id`,
  `instance_id` and artifact file names must each be a single name, and the file must stay inside
  the filesystem destination, symlinks included.
- **`download_package` wrote to any `output_dir`.** `output_dir` is now a directory inside the
  configured output directory (a relative path is taken from there); anything else is refused.
- **`catalog_download_skeleton` and `catalog_download_schema_rdf` did not check `ct_id`.** A
  path-like id is refused before any request, as the other catalog tools already did.
- **`settle_instance` and recover mode followed a symlink out of the output directory.** The
  receipt and the recovered file are written only inside it. A settlement whose receipt cannot be
  written there still returns the receipt, with `receipt_write_error`.
- **`validate_instance` in recover mode raised and lost its report** when the recovered file
  could not be validated again (a prefixed `xsi:type` lost its prefix declaration when the file
  was written). The recovered file keeps the record's own prefixes, and a failure to recover or
  to re-validate is reported in the result (`recovery_error`, `recovered_validation_error`).
- **SQLite queries had no statement timeout.** A progress handler now interrupts a query after
  `query_timeout_seconds`.
- **MariaDB queries had no effective statement timeout.** MariaDB gets `max_statement_time`,
  including a MariaDB server reached through a `mysql://` URL.
- **Unicode-escaped PostgreSQL identifiers (`U&"..."`) could name a refused function.** They are
  refused.
- **The compliance HTML report and the audit dashboard inserted logged values unescaped.** Both
  escape every value.
- **The audit dashboard answered any Host.** It answers only requests whose Host, and Origin if
  sent, is local (localhost, 127.0.0.1, ::1).
- **Type-mismatch annotations stored source values** in `.sdc-cache/annotations/`, which later
  introspections showed again. They now store counts only; sentinel annotations name only the
  fixed sentinel tokens. Annotations written by earlier versions are not rewritten: delete
  `.sdc-cache/annotations/` to clear them. MongoDB field types are the most common type in the
  sample, no longer whichever a set yielded first.
- **New components in `contextual`, or nested under another component, skipped the review
  gate.** Every component ref without a `ct_id` counts, wherever it sits.
- **`submit_approved_assembly` did not check the project again.** It calls
  `verify_project_scope` immediately before the request.
- **`verify_project_scope` reported `verified_private` when SDCStudio did not say.** Without a
  boolean `project_is_public` in the response the status is `unverified`, with a `warning`.
- **ToolsetHub loaded any importable class.** Only the registered toolsets load, exactly as
  registered (module inside `sdc_agents.toolsets`, class, declared scope, `audit_compliant`),
  and the class must be a toolset. The documentation now says the declared scope is not
  enforced at run time.
- **The OpenClaw bridge never sent the MCP `initialize` handshake,** so every MCP-routed tool
  failed. It now initializes each server before the first call, and error results are shown as
  errors. `sdc_audit_summary` passes `agent` and `tool` filters.
- **An unknown tool name over MCP was answered as a success.** It is now an error result
  (`isError: true`), and logged.
- Array columns map to all eight list types of the reference model (`XdNonNegativeIntegerList`
  and `XdPositiveIntegerList` added), and decimal columns also to `XdDouble` and `XdFloat`.
- `openclaw.plugin.json` states the defaults the CLI uses (`limit` 50, `format` json) and lists
  the optional parameters `max_rows`, `table_name`, `xml_dir` and `output_dir`.

### Changed
- Minimum `sdcvalidator` is 4.7.0 (`recover()`).
- `fastapi` is in the `dev` extra, so the dashboard tests run in CI.
- The audit file is created with mode 0600. README and SECURITY.md describe it as an
  append-opened log, not a tamper-evident one.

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
