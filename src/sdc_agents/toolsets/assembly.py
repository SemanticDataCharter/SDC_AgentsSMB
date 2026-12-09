"""Assembly toolset — discover components and assemble data models.

Discovers catalog components matching datasource structure, proposes
Cluster hierarchies, selects contextual components, and calls the
SDCStudio Assembly API to produce published data models.

Supports two assembly modes:
- **Pure reuse**: all components referenced by ct_id → synchronous (HTTP 200)
- **Mixed**: some components need minting (label + data_type) → async (HTTP 202)

Includes HITL review gate for billable minting operations and hybrid
polling for async assembly tasks.

Wallet-aware: raises ``InsufficientFundsError`` on HTTP 402.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Optional

import httpx
from google.adk.tools import FunctionTool
from google.adk.tools.base_toolset import BaseToolset

from sdc_agents.common.audit import AuditLogger, audited
from sdc_agents.common.cache import CacheManager
from sdc_agents.common.config import SDCAgentsConfig
from sdc_agents.common.credits import fmt_credits, to_credits
from sdc_agents.common.exceptions import InsufficientFundsError
from sdc_agents.toolsets.mapping import TYPE_COMPATIBILITY

# Stop words filtered from search keyword extraction
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "in",
        "of",
        "at",
        "to",
        "for",
        "is",
        "on",
        "by",
        "and",
        "or",
        "was",
        "not",
        "with",
        "from",
        "are",
        "has",
        "had",
        "been",
        "were",
        "this",
        "that",
        "ever",
        "told",
        "you",
        "your",
        "its",
        "any",
    }
)


#: Contextual slot of a data model -> the component type the catalog is asked
#: for (``/api/v1/catalog/components/?type=``). Subject and provider are
#: Parties, the protocol is a string, the workflow is a cluster of states, the
#: access control service is a link (dmgen.models.DM).
CONTEXTUAL_SLOT_TYPES: dict[str, str] = {
    "audit": "audit",
    "attestation": "attestation",
    "party": "party",
    "subject": "party",
    "provider": "party",
    "participation": "participation",
    "protocol": "xdstring",
    "workflow": "cluster",
    "acs": "xdlink",
}


class AssemblyToolset(BaseToolset):
    """Toolset for component discovery and data model assembly."""

    _TYPE_NORMALIZE: dict[str, str] = {
        "xdstring": "XdString",
        "xdtoken": "XdToken",
        "xdcount": "XdCount",
        "xdquantity": "XdQuantity",
        "xdboolean": "XdBoolean",
        "xdtemporal": "XdTemporal",
        "xdfloat": "XdFloat",
        "xddouble": "XdDouble",
        "xdordinal": "XdOrdinal",
        "xdlink": "XdLink",
        "xdfile": "XdFile",
        "cluster": "Cluster",
        "units": "Units",
    }

    def __init__(
        self,
        config: SDCAgentsConfig,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._config = config
        self._base_url = config.sdcstudio.base_url.rstrip("/")
        self._cache = CacheManager(config.cache.root)
        self._cache.ensure_dirs()
        self._audit = AuditLogger(config.audit.path, config.audit.log_level)
        self._modeler_project: Optional[str] = None  # Lazy-fetched

        # Set up HTTP client with Token auth
        if http_client:
            self._http = http_client
        else:
            headers = {}
            if config.sdcstudio.api_key:
                headers["Authorization"] = f"Token {config.sdcstudio.api_key}"
            self._http = httpx.AsyncClient(
                base_url=self._base_url,
                headers=headers,
            )

    async def get_tools(self) -> list[FunctionTool]:
        return [
            FunctionTool(self.verify_project_scope),
            FunctionTool(self.discover_components),
            FunctionTool(self.propose_cluster_hierarchy),
            FunctionTool(self.select_contextual_components),
            FunctionTool(self.assemble_model),
            FunctionTool(self.submit_approved_assembly),
            FunctionTool(self.poll_assembly_task),
        ]

    @staticmethod
    def _check_402(resp: httpx.Response) -> None:
        """Raise InsufficientFundsError if the response is HTTP 402."""
        if resp.status_code == 402:
            ct = resp.headers.get("content-type", "")
            data = resp.json() if ct.startswith("application/json") else {}
            est = resp.headers.get(
                "X-SDC-Estimated-Cost",
                data.get("estimated_cost", ""),
            )
            bal = resp.headers.get(
                "X-SDC-Balance-Remaining",
                data.get("balance", data.get("balance_remaining", "")),
            )
            raise InsufficientFundsError(
                message=data.get("error", data.get("detail", "Insufficient credits.")),
                estimated_cost=est,
                balance_remaining=bal,
                # The server's message quotes credits, so carry its credits
                # fields rather than re-deriving them and risking a mismatch
                # between the message and the numbers beside it.
                estimated_cost_credits=data.get("estimated_cost_credits", ""),
                balance_remaining_credits=data.get(
                    "balance_credits", data.get("balance_remaining_credits", "")
                ),
            )

    @staticmethod
    def _extract_wallet_headers(resp: httpx.Response) -> dict:
        """Extract wallet-related headers from a successful response."""
        info = {}
        est = resp.headers.get("X-SDC-Estimated-Cost")
        bal = resp.headers.get("X-SDC-Balance-Remaining")
        if est:
            info["estimated_cost"] = float(est)
        if bal:
            info["balance_remaining"] = float(bal)
        return info

    def _name_similarity(self, name_a: str, name_b: str) -> float:
        """Compute name similarity score between two labels."""
        a = name_a.lower().replace("_", " ").replace("-", " ")
        b = name_b.lower().replace("_", " ").replace("-", " ")
        return SequenceMatcher(None, a, b).ratio()

    @staticmethod
    def _extract_search_keywords(col_name: str, col_description: str) -> list[str]:
        """Extract meaningful search keywords from column metadata.

        Produces multiple query strings ordered by expected precision:
        1. Full description phrase (up to 4 meaningful words)
        2. Individual distinctive words from the description (len >= 5)
        3. Expanded coded column name

        Args:
            col_name: Column name (may be coded, e.g. ``DIABETE4``).
            col_description: Human-readable description (may be empty).

        Returns:
            List of query strings ordered by expected precision.
        """
        queries: list[str] = []

        if col_description:
            # Strip parenthetical units/notes and punctuation
            cleaned_desc = re.sub(r"\([^)]*\)", "", col_description)
            cleaned_desc = re.sub(r"[^a-zA-Z0-9\s]", " ", cleaned_desc)
            words = [
                w
                for w in cleaned_desc.lower().split()
                if w and w not in _STOP_WORDS and len(w) > 2
            ]

            # Full phrase (up to 4 words) — best for precise matches
            if len(words) >= 2:
                queries.append(" ".join(words[:4]))

            # Individual distinctive words (len >= 5) — broader search
            for w in words:
                if len(w) >= 5 and w not in queries:
                    queries.append(w)

        # Expand coded column names: strip trailing digits, split on underscores
        cleaned = re.sub(r"\d+$", "", col_name)
        parts = [
            p.lower()
            for p in re.split(r"[_\-]+", cleaned)
            if p and p.lower() not in _STOP_WORDS and len(p) > 2
        ]
        if parts:
            name_query = " ".join(parts[:2])
            if name_query not in queries:
                queries.append(name_query)

        return queries

    async def _catalog_search(
        self,
        query: str,
        cache: dict[str, list[dict]],
        project: Optional[str] = None,
    ) -> list[dict]:
        """Search the authenticated component list endpoint.

        Args:
            query: Search keyword(s).
            cache: Shared cache dict keyed by ``(query, project)`` to avoid
                redundant API calls.
            project: Optional project ct_id to scope the search.

        Returns:
            List of ``{ct_id, label, type, description, project_name}`` dicts.
        """
        cache_key = f"{query}|{project or ''}"
        if cache_key in cache:
            return cache[cache_key]

        params: dict[str, str | int] = {
            "status": "published",
            "search": query,
            "page_size": 10,
        }
        if project:
            params["project"] = project

        try:
            resp = await self._http.get(
                "/api/v1/dmgen/components/",
                params=params,
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPStatusError, httpx.RequestError):
            cache[cache_key] = []
            return []

        results_raw = data.get("results", data) if isinstance(data, dict) else data
        results: list[dict] = []
        for comp in results_raw:
            raw_type = comp.get("type", comp.get("component_type", ""))
            normalized = self._TYPE_NORMALIZE.get(raw_type.lower(), raw_type)
            results.append(
                {
                    "ct_id": comp.get("ct_id", ""),
                    "label": comp.get("label", ""),
                    "type": normalized,
                    "description": comp.get("description", ""),
                    "project_name": comp.get("project_name", ""),
                }
            )

        cache[cache_key] = results

        # Rate limiting: brief sleep after uncached API call
        await asyncio.sleep(0.2)
        return results

    async def _get_modeler_project(self) -> Optional[str]:
        """Fetch the Modeler's default project ct_id from the SDCStudio API.

        Result is cached for the lifetime of this toolset instance.

        Returns:
            The project ct_id string, or None if not set or unreachable.
        """
        if self._modeler_project is not None:
            return self._modeler_project

        try:
            resp = await self._http.get("/api/v1/auth/modeler/")
            resp.raise_for_status()
            data = resp.json()
            self._modeler_project = data.get("project_ct_id") or None
        except (httpx.HTTPStatusError, httpx.RequestError):
            self._modeler_project = None

        return self._modeler_project

    @audited("assembly")
    async def verify_project_scope(self) -> dict:
        """Verify the Modeler's default project is non-public.

        SDC Agents SMB requires all created components to live in a
        private project. Public catalog components can be browsed and
        reused, but new components must not be created in public projects.

        Returns:
            Dict with project_ct_id, project_name, is_public, and status:
            ``verified_private`` when the server says the project is not
            public, ``unverified`` (with a ``warning``) when it does not say.

        Raises:
            ValueError: If no API key, no Modeler, no default project,
                or project is public.
        """
        start_time = time.monotonic()

        if not self._config.sdcstudio.api_key:
            raise ValueError(
                "API key required for project scope verification. "
                "Set sdcstudio.api_key in your config."
            )

        try:
            resp = await self._http.get("/api/v1/auth/modeler/")
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ValueError(f"Cannot verify project scope: {exc}") from exc

        project_ct_id = data.get("project_ct_id")
        project_name = data.get("project_name", "")
        # Only an explicit boolean counts. A response without the field says
        # nothing about visibility, so the result says "unverified", never
        # "verified_private".
        raw_public = data.get("project_is_public")
        is_public = raw_public if isinstance(raw_public, bool) else None

        if not project_ct_id:
            raise ValueError(
                "No default project set for your SDCStudio Modeler account. "
                "Create a private project in SDCStudio and set it as your default."
            )

        if is_public:
            raise ValueError(
                f'SDCStudio default project "{project_name}" is public (is_public=True). '
                "SDC Agents SMB requires a non-public project for component creation. "
                "Public catalog components can still be browsed and reused. "
                "Set your default project to a private project in SDCStudio."
            )

        result = {
            "project_ct_id": project_ct_id,
            "project_name": project_name,
            "is_public": is_public,
            "status": "verified_private" if is_public is False else "unverified",
        }
        if is_public is None:
            result["warning"] = (
                "SDCStudio did not report whether the default project is public "
                "(no project_is_public in /api/v1/auth/modeler/); its visibility "
                "was not verified."
            )

        self._audit.log(
            agent="assembly",
            tool="verify_project_scope",
            inputs={},
            outputs=result,
            start_time=start_time,
        )
        return result

    @audited("assembly")
    async def discover_components(
        self,
        datasource_name: str,
        schema_ct_id: Optional[str] = None,
        *,
        search_catalog: bool = True,
        project_ct_id: Optional[str] = None,
    ) -> dict:
        """Discover catalog components matching a datasource's structure.

        Uses a catalog-first strategy: searches the published component catalog
        by semantic keywords before falling back to schema-tree matching by type.
        This maximizes reuse and avoids type-inference errors (e.g. SAS doubles
        misclassified as XdQuantity when they should be XdToken/XdOrdinal).

        Args:
            datasource_name: Name of a previously introspected datasource.
            schema_ct_id: Optional schema ct_id to match against. If None,
                matches against all cached schema components.
            search_catalog: If True (default), search the published catalog
                before schema-tree matching. Set to False for backward
                compatibility or testing.
            project_ct_id: Optional project ct_id to scope catalog search.
                When None (default), automatically fetches the Modeler's
                default project from the SDCStudio API. Pass an explicit
                ct_id to override, or set search_catalog=False to skip.

        Returns:
            Dict with datasource, matches list, unmatched columns, and
            catalog_matches count.
        """
        start_time = time.monotonic()

        # Resolve project ct_id: explicit > Modeler API > None
        if search_catalog and project_ct_id is None:
            project_ct_id = await self._get_modeler_project()

        # Load introspection result from cache
        intro_path = self._cache.introspection_path(datasource_name)
        if not intro_path.exists():
            raise FileNotFoundError(
                f"No cached introspection for datasource '{datasource_name}'. "
                "Run introspection first."
            )

        introspection = json.loads(intro_path.read_text())

        # Load schema component tree if specified
        components = []
        if schema_ct_id:
            schema_path = self._cache.schema_path(schema_ct_id)
            if schema_path.exists():
                schema_data = json.loads(schema_path.read_text())
                components = self._extract_components(schema_data)

        # Match columns to components
        columns = introspection.get("columns", [])
        matches = []
        matched_columns = set()
        catalog_match_count = 0
        catalog_cache: dict[str, list[dict]] = {}

        for col in columns:
            col_name = col.get("name", "")
            col_type = col.get("data_type") or col.get("inferred_type", "string")
            col_description = col.get("description", "")

            # --- Phase 1: Catalog search (no type filter) ---
            catalog_matched = False
            if search_catalog:
                keywords = self._extract_search_keywords(col_name, col_description)
                for keyword in keywords:
                    if catalog_matched:
                        break

                    # Step A: Search current project first
                    if project_ct_id:
                        project_results = await self._catalog_search(
                            keyword, catalog_cache, project=project_ct_id
                        )
                        best_cat = None
                        best_cat_score = 0.0
                        for comp in project_results:
                            comp_label = comp.get("label", "")
                            comp_desc = comp.get("description", "")
                            ns = self._name_similarity(col_name, comp_label)
                            ds = (
                                self._name_similarity(col_description, comp_label)
                                if col_description
                                else 0.0
                            )
                            dd = (
                                self._name_similarity(col_description, comp_desc)
                                if col_description and comp_desc
                                else 0.0
                            )
                            score = max(ns, ds, dd)
                            if score > best_cat_score:
                                best_cat_score = score
                                best_cat = comp

                        if best_cat and best_cat_score > 0.5:
                            matches.append(
                                {
                                    "column": col_name,
                                    "ct_id": best_cat["ct_id"],
                                    "label": best_cat["label"],
                                    "type": best_cat["type"],
                                    "score": round(best_cat_score, 4),
                                    "source": "catalog_project",
                                }
                            )
                            matched_columns.add(col_name)
                            catalog_match_count += 1
                            catalog_matched = True
                            continue

                    # Step B: Search all public+published components
                    public_results = await self._catalog_search(keyword, catalog_cache)
                    best_pub = None
                    best_pub_score = 0.0
                    for comp in public_results:
                        comp_label = comp.get("label", "")
                        comp_desc = comp.get("description", "")
                        ns = self._name_similarity(col_name, comp_label)
                        ds = (
                            self._name_similarity(col_description, comp_label)
                            if col_description
                            else 0.0
                        )
                        dd = (
                            self._name_similarity(col_description, comp_desc)
                            if col_description and comp_desc
                            else 0.0
                        )
                        score = max(ns, ds, dd)
                        if score > best_pub_score:
                            best_pub_score = score
                            best_pub = comp

                    if best_pub and best_pub_score > 0.5:
                        matches.append(
                            {
                                "column": col_name,
                                "ct_id": best_pub["ct_id"],
                                "label": best_pub["label"],
                                "type": best_pub["type"],
                                "score": round(best_pub_score, 4),
                                "source": "catalog_public",
                            }
                        )
                        matched_columns.add(col_name)
                        catalog_match_count += 1
                        catalog_matched = True

            if catalog_matched:
                continue

            # --- Phase 2: Schema-tree matching (with type filter, threshold 0.3) ---
            compatible_types = TYPE_COMPATIBILITY.get(col_type, {"XdString"})

            best_match = None
            best_score = 0.0

            for comp in components:
                comp_type = comp.get("type", "")
                if comp_type not in compatible_types:
                    continue

                comp_label = comp.get("label", "")
                name_score = self._name_similarity(col_name, comp_label)
                desc_score = (
                    self._name_similarity(col_description, comp_label) if col_description else 0.0
                )
                score = max(name_score, desc_score)

                if score > best_score:
                    best_score = score
                    best_match = comp

            if best_match and best_score > 0.3:
                matches.append(
                    {
                        "column": col_name,
                        "ct_id": best_match.get("ct_id", ""),
                        "label": best_match.get("label", ""),
                        "type": best_match.get("type", ""),
                        "score": round(best_score, 4),
                    }
                )
                matched_columns.add(col_name)

        unmatched = [
            {
                "name": col.get("name", ""),
                "data_type": col.get("data_type") or col.get("inferred_type", "string"),
                "description": col.get("description", ""),
                "units": col.get("units", ""),
                "enumeration": col.get("enumeration"),
            }
            for col in columns
            if col.get("name", "") not in matched_columns
        ]

        result = {
            "datasource": datasource_name,
            "matches": matches,
            "unmatched": unmatched,
            "catalog_matches": catalog_match_count,
        }

        self._audit.log(
            agent="assembly",
            tool="discover_components",
            inputs={
                "datasource_name": datasource_name,
                "schema_ct_id": schema_ct_id,
                "search_catalog": search_catalog,
                "project_ct_id": project_ct_id,
            },
            outputs={
                "match_count": len(matches),
                "unmatched_count": len(unmatched),
                "catalog_matches": catalog_match_count,
            },
            start_time=start_time,
        )
        return result

    def _extract_components(self, schema_data: dict) -> list[dict]:
        """Recursively extract leaf components from a schema tree."""
        components = []
        for comp in schema_data.get("components", []):
            if comp.get("type") == "Cluster":
                # Recurse into Cluster children
                components.extend(self._extract_components(comp))
            else:
                components.append(comp)
            # Also check children key
            for child in comp.get("children", []):
                if child.get("type") == "Cluster":
                    components.extend(self._extract_components(child))
                elif child not in components:
                    components.append(child)
        return components

    @staticmethod
    def _match_to_component_ref(match: dict) -> dict:
        """Convert a component match dict to a component reference.

        Matched components (with ct_id) become reuse refs (free).
        Unmatched columns (with data_type but no ct_id) become mint refs (billable).
        """
        if match.get("ct_id"):
            return {"ct_id": match["ct_id"]}
        # Mint ref — label + data_type required
        ref: dict = {
            "label": match.get("column", match.get("label", "")),
            "data_type": match.get("data_type", match.get("type", "XdString")),
        }
        if match.get("description"):
            ref["description"] = match["description"]
        if match.get("units"):
            ref["units"] = match["units"]
        if match.get("enumeration"):
            ref["enumeration"] = match["enumeration"]
        return ref

    @audited("assembly")
    async def propose_cluster_hierarchy(
        self,
        datasource_name: str,
        component_matches: list[dict],
        unmatched_columns: Optional[list[dict]] = None,
    ) -> dict:
        """Propose a Cluster hierarchy from datasource structure and matches.

        Args:
            datasource_name: Name of the datasource.
            component_matches: List of component match dicts from discover_components.
            unmatched_columns: Optional list of unmatched column dicts with
                ``name`` and ``data_type`` keys. These become mint-mode
                component refs (billable). If None, unmatched columns are omitted.

        Returns:
            Dict with hierarchy tree, cluster_count, new_component_count, and
            reuse_component_count.
        """
        start_time = time.monotonic()

        # Merge matches and unmatched into a single list with component refs
        all_items = list(component_matches)
        if unmatched_columns:
            for col in unmatched_columns:
                item = {
                    "column": col.get("name", col.get("column", "")),
                    "data_type": col.get("data_type", "XdString"),
                    "description": col.get("description", ""),
                    "units": col.get("units", ""),
                    # No ct_id → mint mode
                }
                if col.get("enumeration"):
                    item["enumeration"] = col["enumeration"]
                all_items.append(item)

        # Determine structure — flat columns vs nested
        nested_groups: dict[str, list[dict]] = {}
        flat_components: list[dict] = []

        for item in all_items:
            col_name = item.get("column", "")
            # Check if column name suggests grouping (e.g., "address.street")
            if "." in col_name:
                group, _ = col_name.rsplit(".", 1)
                nested_groups.setdefault(group, []).append(item)
            else:
                flat_components.append(item)

        # Build hierarchy
        clusters = []
        for group_name, group_items in nested_groups.items():
            clusters.append(
                {
                    "label": group_name.replace(".", "-"),
                    "components": [self._match_to_component_ref(m) for m in group_items],
                    "clusters": [],
                }
            )

        hierarchy = {
            "label": datasource_name.replace("_", "-"),
            "components": [self._match_to_component_ref(m) for m in flat_components],
            "clusters": clusters,
        }

        cluster_count = 1 + len(clusters)  # Root + nested
        new_count = sum(1 for item in all_items if not item.get("ct_id"))
        reuse_count = len(all_items) - new_count

        result = {
            "hierarchy": hierarchy,
            "cluster_count": cluster_count,
            "new_component_count": new_count,
            "reuse_component_count": reuse_count,
        }

        self._audit.log(
            agent="assembly",
            tool="propose_cluster_hierarchy",
            inputs={
                "datasource_name": datasource_name,
                "match_count": len(component_matches),
                "unmatched_count": len(unmatched_columns or []),
            },
            outputs={
                "cluster_count": cluster_count,
                "new_count": new_count,
                "reuse_count": reuse_count,
            },
            start_time=start_time,
        )
        return result

    @audited("assembly")
    async def select_contextual_components(
        self, context_description: Optional[str] = None
    ) -> dict:
        """Select contextual components from default project.

        Queries the catalog for all 9 contextual slot types supported by the
        SDCStudio Assembly API: audit, attestation, party, subject, provider,
        participation, protocol, workflow, and acs.

        Uses the catalog components endpoint with type filtering to find
        published components in the default library project.

        Args:
            context_description: Optional description to guide component selection.

        Returns:
            Dict with contextual component selections and project name.
        """
        start_time = time.monotonic()

        project = self._config.sdcstudio.default_library_project
        if not project:
            raise ValueError(
                "No default_library_project configured in sdcstudio settings. "
                "Set sdcstudio.default_library_project in your config."
            )

        # Fetch each contextual slot from the catalog components endpoint. A
        # slot is a model field; the catalog filters by component TYPE, so each
        # slot is asked for by the type the DM field holds (dmgen.models.DM).
        # Before 4.1.0 the slot name was sent as the type, and the catalog
        # answered an empty list for the five slots that are not type names,
        # so subject, provider, protocol, workflow and acs were silently empty.
        contextual: dict[str, dict | None] = {slot: None for slot in CONTEXTUAL_SLOT_TYPES}

        for slot, component_type in CONTEXTUAL_SLOT_TYPES.items():
            resp = await self._http.get(
                "/api/v1/catalog/components/",
                params={"project": project, "type": component_type},
            )
            resp.raise_for_status()
            data = resp.json()
            results = data.get("results", data) if isinstance(data, dict) else data
            if results:
                comp = results[0]
                contextual[slot] = {
                    "ct_id": comp.get("ct_id", ""),
                    "label": comp.get("label", ""),
                }

        result = {
            "contextual": contextual,
            "project": project,
        }

        self._audit.log(
            agent="assembly",
            tool="select_contextual_components",
            inputs={"context_description": context_description, "project": project},
            outputs=result,
            start_time=start_time,
        )
        return result

    def _has_mint_components(
        self, assembly_tree: dict, contextual: Optional[dict] = None
    ) -> list[dict]:
        """Check if an assembly tree contains components that need minting.

        Returns every component ref without a ct_id (one that needs minting),
        wherever it sits: in ``components``, in a cluster, under another
        component's own ``components`` or ``clusters``, or in ``contextual``.
        """
        mint: list[dict] = []

        def walk(node: dict) -> None:
            for comp in node.get("components", []) or []:
                if not isinstance(comp, dict):
                    continue
                if not comp.get("ct_id"):
                    mint.append(comp)
                walk(comp)
            for cluster in node.get("clusters", []) or []:
                if isinstance(cluster, dict):
                    walk(cluster)

        walk(assembly_tree)
        for ref in (contextual or {}).values():
            refs = ref if isinstance(ref, list) else [ref]
            for r in refs:
                if isinstance(r, dict):
                    if not r.get("ct_id"):
                        mint.append(r)
                    walk(r)
        return mint

    def _count_reuse_components(self, assembly_tree: dict) -> int:
        """Count components with ct_id (reuse, free)."""
        count = sum(1 for c in assembly_tree.get("components", []) if c.get("ct_id"))
        for cluster in assembly_tree.get("clusters", []):
            count += self._count_reuse_components(cluster)
        return count

    @audited("assembly")
    async def assemble_model(
        self,
        title: str,
        description: str,
        assembly_tree: dict,
        contextual: Optional[dict] = None,
    ) -> dict:
        """Assemble a data model by calling the SDCStudio Assembly API.

        Enforces private project scope before assembly. When
        ``assembly.review_before_publish`` is enabled (default) and
        minting is required, writes a review manifest to
        ``.sdc-cache/pending/`` for user approval instead of calling
        the API directly.

        Supports three response modes:
        - **Pending review**: minting needed + review enabled → manifest written
        - **Pure reuse** (HTTP 200): all components have ct_id → sync result
        - **Mixed** (HTTP 202): minting needed, review disabled → async task

        Args:
            title: Title for the new data model.
            description: Description of the data model.
            assembly_tree: Complete assembly tree with hierarchy and components.
                Components may be reuse refs (``{"ct_id": "..."}``}) or mint
                refs (``{"label": "...", "data_type": "..."}``).
            contextual: Optional contextual component references (audit,
                attestation, party, etc.). Each value is a component ref dict.

        Returns:
            Dict with assembly result. Shape depends on response mode:
            - Pending review: ``{mode: "pending_review", manifest_path, summary}``
            - Sync (200): ``{dm_ct_id, title, status, artifact_urls, mode: "sync"}``
            - Async (202): ``{task_id, estimated_cost, mode: "async"}``

        Raises:
            ValueError: If assembly_tree is missing required structure or
                project scope check fails.
            InsufficientFundsError: If wallet balance is insufficient (HTTP 402).
        """
        start_time = time.monotonic()

        # Pre-flight: verify private project scope
        await self.verify_project_scope()

        # Validate assembly tree structure
        if not isinstance(assembly_tree, dict):
            raise ValueError("assembly_tree must be a dict")
        if "label" not in assembly_tree:
            raise ValueError("assembly_tree must have a 'label' key")
        if "components" not in assembly_tree and "clusters" not in assembly_tree:
            raise ValueError("assembly_tree must have 'components' and/or 'clusters'")

        # Check if minting is needed
        mint_components = self._has_mint_components(assembly_tree, contextual)
        reuse_count = self._count_reuse_components(assembly_tree)

        # HITL review gate: if minting needed and review enabled, pause for approval
        if mint_components and self._config.assembly.review_before_publish:
            # Estimate cost (rough: $0.50 per minted component)
            estimated_cost = len(mint_components) * 0.50

            # Get wallet balance for the review summary
            wallet_balance = 0.0
            try:
                if self._config.sdcstudio.api_key:
                    headers = {"Authorization": f"Token {self._config.sdcstudio.api_key}"}
                    resp = await self._http.get("/api/v1/wallet/", headers=headers)
                    if resp.status_code == 200:
                        wallet_data = resp.json()
                        wallet_balance = float(wallet_data.get("balance", 0))
            except Exception:
                pass  # Wallet check is best-effort for the review summary

            # Slugify title for filename
            title_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", title).strip("_").lower()
            if not title_slug:
                title_slug = "assembly"

            manifest = {
                "name": title_slug,
                "title": title,
                "description": description,
                "created": datetime.now(timezone.utc).isoformat(),
                "status": "pending_review",
                "summary": {
                    "reuse_count": reuse_count,
                    "mint_count": len(mint_components),
                    # Credits are what the user is quoted; the USD values stay
                    # for accounting and for older readers of this manifest.
                    "estimated_cost_credits": to_credits(estimated_cost),
                    "wallet_balance_credits": to_credits(wallet_balance),
                    "estimated_cost": estimated_cost,
                    "wallet_balance": wallet_balance,
                },
                "reused_components": [
                    c for c in self._flatten_all_components(assembly_tree) if c.get("ct_id")
                ],
                "mint_components": mint_components,
                "assembly_tree": assembly_tree,
                "contextual": contextual,
            }

            manifest_path = self._cache.pending_path(title_slug)
            manifest_path.write_text(json.dumps(manifest, indent=2, default=str))

            result = {
                "mode": "pending_review",
                "manifest_path": str(manifest_path),
                "summary": manifest["summary"],
                "message": (
                    f"Assembly requires minting {len(mint_components)} new component(s) "
                    f"(estimated cost: {fmt_credits(estimated_cost)} credits). "
                    f"{reuse_count} component(s) will be reused at no cost. "
                    f"Review with: sdc-agents assembly review {title_slug}"
                ),
            }

            self._audit.log(
                agent="assembly",
                tool="assemble_model",
                inputs={"title": title, "mode": "pending_review"},
                outputs=result,
                start_time=start_time,
            )
            return result

        # No review needed — proceed to API call
        return await self._call_assembly_api(
            title, description, assembly_tree, contextual, start_time
        )

    def _flatten_all_components(self, tree: dict) -> list[dict]:
        """Flatten all components from an assembly tree recursively."""
        comps = list(tree.get("components", []))
        for cluster in tree.get("clusters", []):
            comps.extend(self._flatten_all_components(cluster))
        return comps

    async def _call_assembly_api(
        self,
        title: str,
        description: str,
        assembly_tree: dict,
        contextual: Optional[dict],
        start_time: float,
    ) -> dict:
        """Call the SDCStudio Assembly API and return the result.

        Shared implementation used by both assemble_model (direct) and
        submit_approved_assembly (after HITL approval).
        """
        url = f"{self._base_url}/api/v1/dmgen/assemble/"
        payload: dict = {
            "title": title,
            "description": description,
            "data": assembly_tree,
        }
        if contextual:
            payload["contextual"] = contextual

        resp = await self._http.post(url, json=payload)
        self._check_402(resp)
        if resp.status_code == 409:
            # A retired component in the tree (SDCStudio 4.14+): the server names
            # it; pass allow_retired only when the caller means it.
            detail = (
                resp.json()
                if resp.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            raise ValueError(
                f"Assembly refused: {detail.get('error', resp.text)} "
                "(a retired component; choose its successor, or pass allow_retired)"
            )
        resp.raise_for_status()
        data = resp.json()

        if resp.status_code == 202:
            # Async path — components are being minted via agentic pipeline
            raw_cost = data.get("estimated_cost", 0)
            result = {
                "mode": "async",
                "status": data.get("status", "processing"),
                "task_id": data.get("task_id", ""),
                "data_source_ct_id": data.get("data_source_ct_id", ""),
                "estimated_cost": float(raw_cost) if raw_cost else 0.0,
                "new_components": data.get("new_components", 0),
                **self._extract_wallet_headers(resp),
            }
        else:
            # Sync path — pure reuse, DM already published
            result = {
                "mode": "sync",
                "dm_ct_id": data.get("ct_id", ""),
                "title": data.get("title", title),
                "status": "published",
                "artifact_urls": data.get("artifacts", {}),
                **self._extract_wallet_headers(resp),
            }

        self._audit.log(
            agent="assembly",
            tool="assemble_model",
            inputs={"title": title, "mode": result.get("mode")},
            outputs=result,
            start_time=start_time,
        )
        return result

    @audited("assembly")
    async def submit_approved_assembly(self, manifest_name: str) -> dict:
        """Submit a previously approved assembly manifest to the Assembly API.

        Reads the approved manifest from ``.sdc-cache/pending/``, calls
        the Assembly API, and updates the manifest status.

        Args:
            manifest_name: Name of the manifest file (without .json extension).

        Returns:
            Dict with assembly result (same as assemble_model).

        Raises:
            FileNotFoundError: If manifest does not exist.
            ValueError: If manifest status is not 'approved'.
        """
        start_time = time.monotonic()

        manifest_path = self._cache.pending_path(manifest_name)
        if not manifest_path.is_file():
            raise FileNotFoundError(
                f"No pending manifest '{manifest_name}'. "
                "Use 'sdc-agents assembly list-pending' to see available manifests."
            )

        manifest = json.loads(manifest_path.read_text())

        if manifest.get("status") != "approved":
            raise ValueError(
                f"Manifest '{manifest_name}' has status '{manifest.get('status')}', "
                "not 'approved'. Use 'sdc-agents assembly approve' first."
            )

        # The project could have become public since the manifest was written:
        # check again, immediately before the request.
        await self.verify_project_scope()

        result = await self._call_assembly_api(
            title=manifest["title"],
            description=manifest["description"],
            assembly_tree=manifest["assembly_tree"],
            contextual=manifest.get("contextual"),
            start_time=start_time,
        )

        # Update manifest with result
        manifest["status"] = "submitted"
        manifest["result"] = result
        manifest_path.write_text(json.dumps(manifest, indent=2, default=str))

        return result

    @audited("assembly")
    async def poll_assembly_task(
        self,
        task_id: str,
        timeout_seconds: Optional[int] = None,
        poll_interval: Optional[int] = None,
    ) -> dict:
        """Poll an async assembly task until completion or timeout.

        For mixed assemblies (HTTP 202) where components need minting,
        the server-side pipeline runs asynchronously. This tool polls
        the task status.

        If the task completes within timeout, returns the full DM result.
        If still processing after timeout, saves to ``.sdc-cache/pending/``
        and returns a deferred status.

        Args:
            task_id: Task ID from the 202 response.
            timeout_seconds: Max seconds to poll. Defaults to config value.
            poll_interval: Seconds between polls. Defaults to config value.

        Returns:
            Dict with status ("complete" or "deferred"), dm_ct_id (if
            complete), artifact_urls (if complete), or pending_path
            (if deferred).
        """
        start_time = time.monotonic()
        timeout = timeout_seconds or self._config.assembly.poll_timeout_seconds
        interval = poll_interval or self._config.assembly.poll_interval_seconds

        elapsed = 0.0
        while elapsed < timeout:
            try:
                resp = await self._http.get(f"/api/v1/dmgen/tasks/{task_id}/")
                resp.raise_for_status()
                data = resp.json()

                status = data.get("status", "processing")
                if status in ("complete", "completed", "published"):
                    result = {
                        "status": "complete",
                        "task_id": task_id,
                        "dm_ct_id": data.get("dm_ct_id", data.get("ct_id", "")),
                        "title": data.get("title", ""),
                        "artifact_urls": data.get("artifacts", {}),
                    }
                    self._audit.log(
                        agent="assembly",
                        tool="poll_assembly_task",
                        inputs={"task_id": task_id},
                        outputs=result,
                        start_time=start_time,
                    )
                    return result

                if status in ("failed", "error"):
                    result = {
                        "status": "failed",
                        "task_id": task_id,
                        "error": data.get("error", data.get("message", "Assembly failed")),
                    }
                    self._audit.log(
                        agent="assembly",
                        tool="poll_assembly_task",
                        inputs={"task_id": task_id},
                        outputs=result,
                        start_time=start_time,
                    )
                    return result

            except (httpx.HTTPStatusError, httpx.RequestError):
                pass  # Retry on transient errors

            await asyncio.sleep(interval)
            elapsed = time.monotonic() - start_time

        # Timeout exceeded — save as deferred task
        deferred = {
            "task_id": task_id,
            "type": "assembly",
            "submitted": datetime.now(timezone.utc).isoformat(),
            "status": "processing",
        }
        pending_path = self._cache.pending_path(f"task_{task_id}")
        pending_path.write_text(json.dumps(deferred, indent=2))

        result = {
            "status": "deferred",
            "task_id": task_id,
            "pending_path": str(pending_path),
            "message": (
                f"Assembly task {task_id} still processing after {timeout}s. "
                f"Saved to {pending_path}. Check later with: "
                f"sdc-agents assembly list-pending"
            ),
        }

        self._audit.log(
            agent="assembly",
            tool="poll_assembly_task",
            inputs={"task_id": task_id, "timeout_seconds": timeout},
            outputs=result,
            start_time=start_time,
        )
        return result
