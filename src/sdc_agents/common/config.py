"""Configuration loading and validation for SDC Agents SMB.

Loads YAML config with ${VAR} environment variable substitution.
Fails closed: missing env vars raise KeyError immediately.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, Literal, Optional

import yaml
from pydantic import BaseModel, Field

_ENV_VAR_PATTERN = re.compile(r"\$\{([^}]+)\}")


def _substitute_env_vars(value: str) -> str:
    """Replace ${VAR} placeholders with environment variable values.

    Raises KeyError if an environment variable is not set (fail closed).
    """

    def _replace(match: re.Match) -> str:
        var_name = match.group(1)
        return os.environ[var_name]  # KeyError if missing — intentional

    return _ENV_VAR_PATTERN.sub(_replace, value)


def _walk_and_substitute(obj: object) -> object:
    """Recursively substitute env vars in strings within nested dicts/lists."""
    if isinstance(obj, str):
        return _substitute_env_vars(obj)
    if isinstance(obj, dict):
        return {k: _walk_and_substitute(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_walk_and_substitute(item) for item in obj]
    return obj


class SDCStudioConfig(BaseModel):
    """SDCStudio API connection settings."""

    base_url: str = "https://sdcstudio.axius-sdc.com"
    api_key: Optional[str] = None  # SDCStudio API key (settlement, assembly, wallet)
    toolbox_url: Optional[str] = None  # MCP Toolbox server URL (optional)
    default_library_project: Optional[str] = None  # Default project for contextual components


class ModelConfig(BaseModel):
    """LLM model configuration for local inference via Ollama."""

    default: str = "ollama_chat/gemma4:26b"
    ollama_base_url: str = "http://localhost:11434"


class CacheConfig(BaseModel):
    """Local cache settings."""

    root: str = ".sdc-cache"
    ttl_hours: int = 24


class AuditConfig(BaseModel):
    """Audit logging settings."""

    path: str = ".sdc-cache/audit.jsonl"
    log_level: Literal["standard", "verbose"] = "standard"


class DatasourceConfig(BaseModel):
    """A single datasource definition."""

    type: Literal["sql", "csv", "json", "mongodb", "notion", "sheets", "airtable"]
    connection_string: Optional[str] = None
    path: Optional[str] = None
    jsonpath: Optional[str] = None  # JSONPath expression for JSON datasources
    database: Optional[str] = None  # MongoDB database name
    collection: Optional[str] = None  # MongoDB collection name
    metadata_path: Optional[str] = None  # Path to sidecar metadata JSON
    query_timeout_seconds: int = Field(default=30, gt=0)  # SQL statement timeout
    # SQL only. Set true to state that the connection's database role can only
    # read. Needed for dialects with no session read-only setting (SQL Server,
    # Snowflake, Databricks, ...), which are otherwise refused.
    read_only_role: bool = False
    # Notion (pip install sdc-agents-smb[notion])
    notion_token: Optional[str] = None
    notion_database_id: Optional[str] = None
    # Google Sheets (pip install sdc-agents-smb[sheets])
    sheets_credentials: Optional[str] = None  # Path to service account JSON
    spreadsheet_id: Optional[str] = None
    sheet_name: Optional[str] = None  # Specific sheet (default: first)
    # Airtable (pip install sdc-agents-smb[airtable])
    airtable_token: Optional[str] = None
    airtable_base_id: Optional[str] = None
    airtable_table: Optional[str] = None


class DestinationConfig(BaseModel):
    """A single distribution destination."""

    type: Literal["fuseki", "graphdb", "neo4j", "rest_api", "filesystem"]
    endpoint: Optional[str] = None
    auth: Optional[str] = None
    method: Optional[str] = None  # POST/PUT for rest_api
    headers: Optional[Dict[str, str]] = None  # Custom headers for rest_api
    database: Optional[str] = None  # Neo4j database
    path: Optional[str] = None  # Filesystem path pattern
    create_directories: bool = False  # Filesystem: create dirs
    upload_method: str = "named_graph"  # Triplestore: upload method
    graph_uri_from: str = "manifest"  # Triplestore: graph URI source


class OutputConfig(BaseModel):
    """Output generation settings."""

    directory: str = "./output"
    formats: list[str] = Field(default_factory=lambda: ["xml"])


class KnowledgeSourceConfig(BaseModel):
    """A single knowledge source definition."""

    type: Literal["csv", "json", "ttl", "markdown", "txt", "pdf", "docx"]
    path: str


class KnowledgeConfig(BaseModel):
    """Knowledge index settings."""

    vector_store: Literal["chroma"] = "chroma"
    vector_store_path: str = ".sdc-cache/knowledge/"
    sources: Dict[str, KnowledgeSourceConfig] = Field(default_factory=dict)


class AssemblyConfig(BaseModel):
    """Assembly workflow settings for HITL review and async polling."""

    review_before_publish: bool = True
    poll_timeout_seconds: int = 60
    poll_interval_seconds: int = 5


class NotificationConfig(BaseModel):
    """A notification destination for pipeline status updates."""

    type: Literal["slack_webhook", "telegram", "email"]
    webhook_url: Optional[str] = None  # Slack
    bot_token: Optional[str] = None  # Telegram
    chat_id: Optional[str] = None  # Telegram
    smtp_host: Optional[str] = None  # Email
    smtp_port: int = 587  # Email
    smtp_user: Optional[str] = None  # Email
    smtp_password: Optional[str] = None  # Email
    from_address: Optional[str] = None  # Email
    to_addresses: list[str] = Field(default_factory=list)  # Email


class PipelineStep(BaseModel):
    """A single step in a scheduled pipeline."""

    agent: str
    tool: str
    args: dict = Field(default_factory=dict)


class ScheduleJobConfig(BaseModel):
    """A scheduled pipeline job."""

    cron: str
    steps: list[PipelineStep]
    notify_on: list[str] = Field(default_factory=lambda: ["error"])


class SDCAgentsConfig(BaseModel):
    """Top-level configuration for SDC Agents SMB."""

    sdcstudio: SDCStudioConfig = Field(default_factory=SDCStudioConfig)
    model: ModelConfig = Field(default_factory=ModelConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    assembly: AssemblyConfig = Field(default_factory=AssemblyConfig)
    datasources: Dict[str, DatasourceConfig] = Field(default_factory=dict)
    output: OutputConfig = Field(default_factory=OutputConfig)
    destinations: Dict[str, DestinationConfig] = Field(default_factory=dict)
    knowledge: KnowledgeConfig = Field(default_factory=KnowledgeConfig)
    notifications: Dict[str, NotificationConfig] = Field(default_factory=dict)
    schedules: Dict[str, ScheduleJobConfig] = Field(default_factory=dict)


def load_config(path: str | Path) -> SDCAgentsConfig:
    """Load and validate configuration from a YAML file.

    Environment variables in ${VAR} syntax are substituted before validation.
    Missing environment variables cause an immediate KeyError (fail closed).

    Args:
        path: Path to the YAML configuration file.

    Returns:
        Validated SDCAgentsConfig instance.

    Raises:
        FileNotFoundError: If the config file doesn't exist.
        KeyError: If a referenced environment variable is not set.
    """
    raw = Path(path).read_text()
    data = yaml.safe_load(raw)
    substituted = _walk_and_substitute(data)
    return SDCAgentsConfig.model_validate(substituted)
