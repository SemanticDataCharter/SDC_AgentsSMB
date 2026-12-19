# SDC Agents SMB

> **Retired.** SDC Agents SMB 4.2.1 is the last release, and this repository is archived. Use
> [SDC Agents](https://github.com/SemanticDataCharter/SDC_Agents) (`pip install sdc-agents`) instead:
> from 4.10.0 it serves each toolset as an MCP server for any MCP client, and its built-in runner
> (`sdc-agents run`) drives the toolsets with a local model through Ollama or any other
> OpenAI-compatible endpoint, with no Google API key. This package receives no further
> updates or fixes.

Purpose-scoped ADK agents for SDC4 data operations — **SMB Edition**.

Designed for personal and small/medium business usage. Uses a local LLM via [Ollama](https://ollama.com) instead of a Google API key, while connecting to the commercial [SDCStudio](https://sdcstudio.axius-sdc.com) SaaS backend for catalog and assembly APIs.

These are **design-time** tools: they read the data sources you already have, read-only, and help you build SDC4 data models in SDCStudio (introspection, component discovery, mapping suggestions, and assembly with a review gate). The Generator and Validation agents produce sample records for testing a model.

> **Not for operational ingest.** SDC Agents SMB are not the path for live data. Records are created by the application SDCStudio generates from a published model (a Django app stack, or a Supabase kit for your own TypeScript app), which checks each record against the model as it is stored. See SDCStudio's [App Generation guide](https://axius-sdc.com/docs/user-guides/app-generation.html).

## Positioning

| | **SDC Agents** | **SDC Agents SMB** | **SDC Agents Sovereign** |
|---|---|---|---|
| Target | Enterprise | Personal / SMB | Air-gapped / Regulated |
| Backend | SDCStudio SaaS | SDCStudio SaaS | SDCStudioSov (local) |
| LLM | Gemini (Google API key) | Local via Ollama | Local via Ollama |
| Google API Key | Required | **Not required** | Not required |
| BigQuery | Yes | No | No |
| Vertex AI Search | Yes | No | No |
| Wallet/Billing | Yes | Yes | No (site-licensed) |

## Agents

8 purpose-scoped agents with 38 core tools, plus the ToolsetHub plugins:

| Agent | Tools | Network | Datasource | Purpose |
|---|---|---|---|---|
| Catalog | 8 | HTTPS | None | Discover schemas, download schemas, artifacts and packages |
| Introspect | 6+ | None | Read-only | Extract datasource structure (SQL, CSV, JSON, MongoDB + ToolsetHub) |
| Mapping | 3 | None | None | Map columns to semantic components |
| Generator | 3 | None | Read-only | Produce sample XML records to test a model |
| Validation | 3 | HTTPS | None | Validate sample records locally; settle an exchange on the Verifiable Settlement Layer |
| Distribution | 5 | Local | None | Load SDC4 ontologies and schema RDF into a development triplestore; package routing deprecated |
| Knowledge | 3 | None | Read-only | Ingest context into ChromaDB vector store |
| Assembly | 7 | HTTPS | None | Discover components, HITL review, assemble data models |

Introspect dynamically loads ToolsetHub plugins — install `[notion]`, `[sheets]`, or `[airtable]` for SMB-native datasource support.

## Features

### Design-time workflow
- **Introspect** datasources with 13-field standardized column analysis and 10 type inference patterns
- **Discover** matching catalog components with type compatibility scoring
- **HITL review gate** for billable minting operations — see costs before committing
- **Assemble** data models via the SDCStudio Assembly API (sync + async with hybrid polling)
- **Download** published data model packages (.zip with XSD, XML, JSON, JSON-LD, HTML, SHA1)
- **Generate** sample XML records from mapped datasource rows, to test a model
- **Validate** sample records locally with [`sdcvalidator`](https://pypi.org/project/sdcvalidator/) against the model's published XSD 1.1 schema (deterministic, not probabilistic; free, and offline once the schema is cached). Each record's own `dm-<ct_id>` names its schema, fetched once from the public catalog into `.sdc-cache/schemas/`. Errors come in SDC4's two tiers, structural and semantic; `mode='recover'` writes a `<name>.recovered.xml` with invalid values flagged as ExceptionalValues
- **Settle** one exchange on the Verifiable Settlement Layer (`settle_instance`, 1,000 credits) for a signed Settlement Receipt, written beside the record as `<name>.receipt.json`. Each call sends an Idempotency-Key, so a retry returns the first response instead of settling twice
- **Bootstrap** a development triplestore with the SDC4 ontologies and a model's schema RDF

### SMB-Native Datasources (ToolsetHub)
- **Notion** — database properties, relations, rollups, select options (`pip install sdc-agents-smb[notion]`)
- **Google Sheets** — headers, inferred column types, sheet metadata (`pip install sdc-agents-smb[sheets]`)
- **Airtable** — field types, linked records, formula/lookup fields (`pip install sdc-agents-smb[airtable]`)
- Community extensible — add HubSpot, QuickBooks, Salesforce by following the reference pattern

### Automation
- **Scheduler** — cron-based pipeline automation via APScheduler (`sdc-agents schedule run`)
- **Notifications** — push status to Slack webhooks, Telegram bots, or SMTP email
- **Pipeline templates** — 7 bundled workflows (`sdc-agents pipeline run healthcare-csv -p datasource=patients`)

### Data Governance
- **Schema drift detection** — compare current structure against cached previous introspection, alerts on changes
- **Data annotations** — agents auto-detect anomalies (null violations, mixed date formats, sentinel values); users add manual notes; annotations persist across sessions and auto-merge into future introspections
- **Cross-datasource lineage** — track data flow from source through mapping, generation and validation
- **Exceptional Values on generation** — when the model's XSD is cached, each generated value that does not conform to the model is kept and tagged with an ExceptionalValue (see [Generated values and Exceptional Values](#generated-values-and-exceptional-values))
- **Compliance reports** — generate JSON/Markdown/HTML evidence from audit + lineage logs (`sdc-agents compliance report`)
- **Audit log** — every tool call, including calls that fail or are refused, logged with credential redaction to `.sdc-cache/audit.jsonl`

### Integrations
- **MCP server mode** — serve any agent as an MCP server for Claude Desktop, Cursor, etc.
- **Audit dashboard** — web UI for browsing, filtering, and exporting audit records (`sdc-agents audit serve`)
- **OpenClaw skill** — 9-tool bridge exposing SDC tools to OpenClaw's messaging platform ecosystem

## Quick Start

### 1. Install Ollama and pull a model

```bash
# Install Ollama: https://ollama.com/download
ollama pull gemma4:26b
```

### 2. Install SDC Agents SMB

```bash
pip install sdc-agents-smb

# Optional extras:
pip install sdc-agents-smb[knowledge]                    # PDF, DOCX, ChromaDB
pip install sdc-agents-smb[notion,sheets,airtable]       # SMB datasources
pip install sdc-agents-smb[dashboard]                    # Audit dashboard web UI
```

### 3. Configure

```bash
cp sdc-agents.example.yaml sdc-agents.yaml
# Edit sdc-agents.yaml with your SDCStudio URL, API key, and datasources
```

Make the SDCStudio API key in Settings, API Keys, and choose **My own tools and scripts** under **What is this key for?**.

### 4. Run

```bash
# MCP mode — serve an agent as an MCP server
sdc-agents serve --mcp catalog
sdc-agents serve --mcp introspect

# Check configuration and installed toolsets
sdc-agents info
sdc-agents toolset list
sdc-agents validate-config

# Run a pipeline template
sdc-agents pipeline list
sdc-agents pipeline run healthcare-csv -p datasource=patient_csv

# Start the scheduler
sdc-agents schedule list
sdc-agents schedule run

# View audit log and dashboard
sdc-agents audit show --last 24h
sdc-agents audit serve --port 8080

# Manage data annotations
sdc-agents annotate list-all
sdc-agents annotate add my_csv email "EU rows use comma decimal separator"

# Assembly review workflow
sdc-agents assembly list-pending
sdc-agents assembly review quarterly_model
sdc-agents assembly approve quarterly_model

# Generate compliance report
sdc-agents compliance report --format html --last 30d -o report.html
```

### 5. ADK mode (standalone agent)

```python
from sdc_agents.agents.catalog import create_catalog_agent
from sdc_agents.common.config import load_config

config = load_config("sdc-agents.yaml")
agent = create_catalog_agent(config)
# model defaults to ollama_chat/gemma4:26b from config
```

## Model Configuration

The default model is `ollama_chat/gemma4:26b`. Configure in `sdc-agents.yaml`:

```yaml
model:
  default: "ollama_chat/gemma4:26b"
  ollama_base_url: "http://localhost:11434"
```

### Tested Models

| Model | Size | Tool Calling | Notes |
|---|---|---|---|
| `gemma4:26b` | 26B MoE | Native | Recommended default |
| `qwen3.5:32b` | 32B | Native | Strong reasoning |
| `llama3.1:8b` | 8B | Native | Lightweight option |

Any Ollama model with tool-calling support should work. Use the `ollama_chat/` prefix for chat models.

## Generated values and Exceptional Values

The Generator inserts each source value as text (XML-escaped) and parses every
instance before it is returned or written; an instance that does not parse, or
that carries a DOCTYPE, is refused and nothing is written.

When the model's XSD is in the cache (`.sdc-cache/schemas/dm-<ct_id>.xsd`, where
`catalog_download_schema_xsd` puts it), each generated instance is validated
with `sdcvalidator`. A value that does not conform to the model is **kept** and
tagged with an ExceptionalValue (ISO 21090 null flavor, for example `INV`
Invalid) beside it, as `sdcvalidator`'s recover mode does: at most one per
component, and a component that already carries one is left as it is.

Nothing is silent. `generate_instance` and `generate_preview` return:

- `conformance_status`: `valid`, `tagged` (every error is covered by an
  ExceptionalValue), `untagged_errors`, `structural_errors` (the shape is wrong,
  so there is no value to tag; reported with the errors), or `not_checked` (no
  cached XSD; the result says how to get one);
- `exceptional_values`: one entry per tagged value, with `path`, `code`, `name`,
  `reason` and `inserted`;
- `conformance`: the full report, including any errors left uncovered.

`generate_batch` reports the rows per status, every tagged row and the total.
The audit log records the status, the count and each tagged value's path and
code at every log level; the reason, which can quote the source value, only at
`verbose`. The Generator stays offline: it never fetches the schema itself.

## Security Model

- **Purpose scoping** — each agent has a narrow tool set, no mega-agent
- **Security isolation** — no agent has both datasource access AND network access
- **Project scope check** — before assembling and again before submitting an approved manifest, `verify_project_scope` refuses a default project SDCStudio reports as public. When SDCStudio does not report the project's visibility, the status is `unverified` with a warning, and assembly proceeds
- **Read-only datasources** — a SQL query must parse as a single `SELECT` (or `WITH ... SELECT`); it runs on a read-only connection with a statement timeout (PostgreSQL `statement_timeout`, MySQL `max_execution_time`, MariaDB `max_statement_time`, SQLite an interrupting progress handler) and is always rolled back. Dialects with no session read-only setting (SQL Server, Snowflake, Databricks) need `read_only_role: true`
- **Structure-only cache** — the shared `.sdc-cache` and the audit log hold column names, types, counts and constraints, never source values
- **Credential redaction** — audit logger redacts values under keys containing `connection`, `token`, `key`, `password`, `passwd`, `pwd`, `secret`, `auth`, `credential`, `dsn`, `webhook` or `cookie`, and credentials inside string values (a password in a URL, an `Authorization` value, a Telegram bot path, a Slack webhook path). Notification failures report the HTTP status or error class, never the request URL
- **Path confinement** — validation, distribution, generation and `download_package` read and write only inside the configured output directory (symlinks included); names from a package manifest must stay inside the filesystem destination
- **Audit log** — every tool call, including failed and refused calls, logged to `.sdc-cache/audit.jsonl` (opened for append, mode 0600). It is not tamper-evident: anyone who can write as the same OS user can rewrite it. The compliance report counts lines it cannot parse
- **Audit dashboard** — binds to 127.0.0.1 and answers only requests whose Host (and Origin, if sent) is local
- **ToolsetHub registry** — only the registered toolsets load, exactly as registered (module, class and declared scope); anything else is refused before import. The declared network hosts, datasource types and file access document each toolset's scope; they are not enforced while it runs

## Development

### Environment

**This repo needs its own environment, and that is not a preference.**
`SDC_Agents` and `SDC_AgentsSMB` both provide the module `sdc_agents`, so they
cannot coexist: install both and `import sdc_agents` resolves to whichever
landed last, which means a test run can silently exercise the wrong repo while
reporting success. It also depends on `google-adk`, which SDCStudio removed
deliberately, so the SDCStudio environment cannot run these tests either.

```bash
conda env create -f environment.yml
conda activate SDC_AgentsSMB
pip install -e ".[dev]"
pytest -q
```

CI runs `ruff check`, then `black --check`, then `pytest`. Run the formatters
before pushing.

### Releasing

**Two steps, and merging alone ships nothing.** `release.yml` triggers on a
**tag**, not on a push to `main`. Merging publishes the Docker image and
nothing else, which looks like a finished release.

```bash
# after the PR is merged and main carries the new version
git checkout main && git pull
git tag -s v4.2.0 -m "4.2.0"   # signed; must match `version` in pyproject.toml
git push origin v4.2.0
```

The tag builds and publishes to PyPI. `__version__` derives from the installed
distribution, so only `pyproject.toml` needs the bump.

## Documentation

- [Repository Guide](docs/ecosystem/REPOSITORY_GUIDE.md) — catalog of all SDC FOSS repos
- [Architecture Overview](docs/ecosystem/ARCHITECTURE_OVERVIEW.md) — how the stack fits together
- [ClawFeatures](docs/design/ClawFeatures.md) — competitive positioning vs OpenClaw
- [PRD](docs/design/SDC_AGENTS_SMB_PRD.md) — product requirements document

## License

Apache License 2.0 — see [LICENSE](LICENSE).
