"""CRM specialist contexts: ACID commits, field ownership, revenue rollups."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from uuid import UUID

from aiorg import blobs, commit, db
from aiorg.jsonutil import jsonable
from aiorg.uuid7 import uuid7

if TYPE_CHECKING:
    from aiorg.auth import AuthContext

ACCOUNTS_PATH = "crm/accounts"
OPPORTUNITIES_PATH = "crm/opportunities"
CONTACTS_PATH = "crm/contacts"

ACCOUNT_SCHEMA_REF = "specialist.crm_account"
OPPORTUNITY_SCHEMA_REF = "specialist.crm_opportunity"
CONTACT_SCHEMA_REF = "specialist.crm_contact"

ACCOUNT_COMMERCIAL_FIELDS = frozenset(
    {"name", "domain", "lifecycle_stage", "owner", "arr_cents", "renewal_date"}
)
ACCOUNT_OPERATIONAL_FIELDS = frozenset(
    {"relationship_status", "health_score", "next_step", "summary"}
)

OPPORTUNITY_COMMERCIAL_FIELDS = frozenset(
    {
        "account_context_id",
        "name",
        "stage",
        "amount_cents",
        "probability_pct",
        "close_date",
        "is_closed",
        "is_won",
        "owner",
    }
)
OPPORTUNITY_OPERATIONAL_FIELDS = frozenset(
    {"qualification_framework", "qualification_summary", "next_step", "blockers"}
)

CONTACT_COMMERCIAL_FIELDS = frozenset(
    {"account_context_id", "full_name", "email", "title", "phone"}
)
CONTACT_OPERATIONAL_FIELDS = frozenset({"role", "sentiment", "notes"})


class CommercialFieldLockedError(ValueError):
    """Raised when a caller attempts to mutate Salesforce-owned commercial fields."""


def _serialize_payload(
    *,
    schema_ref: str,
    commercial: dict[str, Any],
    operational: dict[str, Any],
    narrative: str,
) -> str:
    body = {
        "schema_ref": schema_ref,
        "commercial": commercial,
        "operational": operational,
        "narrative": narrative,
    }
    return json.dumps(body, sort_keys=True, default=str)


def _parse_payload(raw: str) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid CRM payload")
    return {
        "schema_ref": data.get("schema_ref"),
        "commercial": dict(data.get("commercial") or {}),
        "operational": dict(data.get("operational") or {}),
        "narrative": data.get("narrative") or "",
    }


def _load_context_payload(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    schema_ref: str,
    projection_loader,
) -> dict[str, Any]:
    raw = blobs.read_context_markdown(conn, tenant_id=tenant_id, context_id=context_id)
    if raw:
        try:
            parsed = _parse_payload(raw)
            if parsed.get("schema_ref") == schema_ref or parsed.get("commercial"):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    return projection_loader(conn, tenant_id=tenant_id, context_id=context_id)


def _split_account_data(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str]:
    commercial = dict(data.get("commercial") or {})
    operational = dict(data.get("operational") or {})
    narrative = data.get("narrative") or ""
    for key, value in data.items():
        if key in ("commercial", "operational", "narrative"):
            continue
        if key in ACCOUNT_COMMERCIAL_FIELDS:
            commercial[key] = value
        elif key in ACCOUNT_OPERATIONAL_FIELDS:
            operational[key] = value
    if "name" not in commercial:
        raise ValueError("name is required")
    return commercial, operational, narrative


def _split_opportunity_data(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str]:
    commercial = dict(data.get("commercial") or {})
    operational = dict(data.get("operational") or {})
    narrative = data.get("narrative") or ""
    for key, value in data.items():
        if key in ("commercial", "operational", "narrative"):
            continue
        if key in OPPORTUNITY_COMMERCIAL_FIELDS:
            commercial[key] = value
        elif key in OPPORTUNITY_OPERATIONAL_FIELDS:
            operational[key] = value
    if "account_context_id" not in commercial or "name" not in commercial:
        raise ValueError("account_context_id and name are required")
    return commercial, operational, narrative


def _split_contact_data(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str]:
    commercial = dict(data.get("commercial") or {})
    operational = dict(data.get("operational") or {})
    narrative = data.get("narrative") or ""
    for key, value in data.items():
        if key in ("commercial", "operational", "narrative"):
            continue
        if key in CONTACT_COMMERCIAL_FIELDS:
            commercial[key] = value
        elif key in CONTACT_OPERATIONAL_FIELDS:
            operational[key] = value
    if "account_context_id" not in commercial or "full_name" not in commercial:
        raise ValueError("account_context_id and full_name are required")
    return commercial, operational, narrative


def _account_from_projection(conn, *, tenant_id: UUID, context_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select name, domain, lifecycle_stage, owner, arr_cents, renewal_date,
                   relationship_status, health_score, next_step, summary
            from crm_accounts
            where tenant_id = %s and context_id = %s
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise ValueError("account not found")
    commercial = {
        "name": row["name"],
        "domain": row["domain"],
        "lifecycle_stage": row["lifecycle_stage"],
        "owner": row["owner"],
        "arr_cents": row["arr_cents"],
        "renewal_date": row["renewal_date"],
    }
    operational = {
        "relationship_status": row["relationship_status"],
        "health_score": row["health_score"],
        "next_step": row["next_step"],
        "summary": row["summary"],
    }
    return {
        "schema_ref": ACCOUNT_SCHEMA_REF,
        "commercial": commercial,
        "operational": operational,
        "narrative": "",
    }


def _opportunity_from_projection(conn, *, tenant_id: UUID, context_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select account_context_id, name, stage, amount_cents, probability_pct,
                   close_date, is_closed, is_won, owner,
                   qualification_framework, qualification_summary, next_step, blockers
            from crm_opportunities
            where tenant_id = %s and context_id = %s
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise ValueError("opportunity not found")
    commercial = {
        "account_context_id": row["account_context_id"],
        "name": row["name"],
        "stage": row["stage"],
        "amount_cents": row["amount_cents"],
        "probability_pct": row["probability_pct"],
        "close_date": row["close_date"],
        "is_closed": row["is_closed"],
        "is_won": row["is_won"],
        "owner": row["owner"],
    }
    operational = {
        "qualification_framework": row["qualification_framework"],
        "qualification_summary": row["qualification_summary"],
        "next_step": row["next_step"],
        "blockers": row["blockers"],
    }
    return {
        "schema_ref": OPPORTUNITY_SCHEMA_REF,
        "commercial": commercial,
        "operational": operational,
        "narrative": "",
    }


def _contact_from_projection(conn, *, tenant_id: UUID, context_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select account_context_id, full_name, email, title, phone, role, sentiment
            from crm_contacts
            where tenant_id = %s and context_id = %s
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise ValueError("contact not found")
    commercial = {
        "account_context_id": row["account_context_id"],
        "full_name": row["full_name"],
        "email": row["email"],
        "title": row["title"],
        "phone": row["phone"],
    }
    operational = {
        "role": row["role"],
        "sentiment": row["sentiment"],
        "notes": "",
    }
    return {
        "schema_ref": CONTACT_SCHEMA_REF,
        "commercial": commercial,
        "operational": operational,
        "narrative": "",
    }


def _ensure_account_exists(conn, *, tenant_id: UUID, account_context_id: UUID) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select 1 from crm_accounts where tenant_id = %s and context_id = %s",
            (tenant_id, account_context_id),
        )
        if not cur.fetchone():
            raise ValueError("account not found")


def ensure_crm_collections(conn, tenant_id: UUID) -> dict[str, UUID]:
    """Ensure CRM collection contexts exist; return their ids by key."""
    specs = (
        (
            "accounts",
            ACCOUNTS_PATH,
            "Accounts",
            ACCOUNT_SCHEMA_REF,
            {},
            "Prospect and customer accounts with commercial and relationship state",
        ),
        (
            "opportunities",
            OPPORTUNITIES_PATH,
            "Opportunities",
            OPPORTUNITY_SCHEMA_REF,
            {},
            "Active deals, stages, and qualification state",
        ),
        (
            "contacts",
            CONTACTS_PATH,
            "Contacts",
            CONTACT_SCHEMA_REF,
            {"canvas_hidden": True},
            "",
        ),
    )
    out: dict[str, UUID] = {}
    for key, path, title, schema_ref, extra_metadata, description in specs:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (tenant_id, path),
            )
            row = cur.fetchone()
            if row:
                out[key] = row["id"]
                cur.execute(
                    """
                    update contexts
                    set description = %s,
                        collection_mode = 'keyed',
                        metadata = metadata || %s::jsonb,
                        updated_at = now()
                    where tenant_id = %s and id = %s
                    """,
                    (description, db.jsonb(extra_metadata), tenant_id, row["id"]),
                )
                continue

            context_id = uuid7()
            metadata = dict(extra_metadata)
            cur.execute(
                """
                insert into contexts (
                  id, tenant_id, node_kind, path, title, description, collection_mode,
                  index_for_retrieval, metadata, schema_ref, department
                ) values (%s, %s, 'collection', %s, %s, %s, 'keyed', false, %s, %s, %s)
                """,
                (
                    context_id,
                    tenant_id,
                    path,
                    title,
                    description,
                    db.jsonb(metadata),
                    schema_ref,
                    "sales",
                ),
            )
            out[key] = context_id
    return out


def _ensure_salesforce_connection(conn, tenant_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from connector_connections
            where tenant_id = %s and connector_type = 'salesforce'
            order by created_at
            limit 1
            """,
            (tenant_id,),
        )
        row = cur.fetchone()
        if row:
            return row["id"]

        connection_id = uuid7()
        cur.execute(
            """
            insert into connector_connections (
              id, tenant_id, connector_type, name, secret_ref, masked_hint, metadata
            ) values (%s, %s, 'salesforce', %s, %s, %s, %s)
            """,
            (
                connection_id,
                tenant_id,
                "salesforce-platform",
                "env:SALESFORCE_TOKEN",
                "••••sfdc",
                db.jsonb({"managed": "platform"}),
            ),
        )
        return connection_id


def _upsert_external_link(
    conn,
    *,
    tenant_id: UUID,
    connection_id: UUID,
    context_id: UUID,
    external_type: str,
    external_id: str,
    version_id: UUID,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into external_object_links (
              id, tenant_id, connection_id, context_id, external_system, external_type,
              external_id, direction, last_synced_version_id, last_synced_at
            ) values (%s, %s, %s, %s, 'salesforce', %s, %s, 'bidirectional', %s, now())
            on conflict (tenant_id, connection_id, external_type, external_id)
            do update set
              context_id = excluded.context_id,
              last_synced_version_id = excluded.last_synced_version_id,
              last_synced_at = now(),
              updated_at = now()
            """,
            (uuid7(), tenant_id, connection_id, context_id, external_type, external_id, version_id),
        )


def _lookup_external_context(
    conn, *, tenant_id: UUID, connection_id: UUID, external_type: str, external_id: str
) -> UUID | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select context_id from external_object_links
            where tenant_id = %s and connection_id = %s
              and external_type = %s and external_id = %s
            """,
            (tenant_id, connection_id, external_type, external_id),
        )
        row = cur.fetchone()
    return row["context_id"] if row else None


def create_account(
    conn,
    *,
    tenant_id: UUID,
    data: dict[str, Any],
    actor_type: str = "human",
    actor_id: str = "api",
    commercial_source: str = "aiorg",
    change_summary: str = "Created account",
    source_version_ids: list[UUID] | None = None,
) -> UUID:
    commercial, operational, narrative = _split_account_data(data)
    collections = ensure_crm_collections(conn, tenant_id)
    doc_path = f"{ACCOUNTS_PATH}/{uuid7()}"
    payload = _serialize_payload(
        schema_ref=ACCOUNT_SCHEMA_REF,
        commercial=commercial,
        operational=operational,
        narrative=narrative,
    )
    context_id, version_id = commit.create_collection_child_document(
        conn,
        tenant_id=tenant_id,
        parent_collection_id=collections["accounts"],
        path=doc_path,
        title=commercial["name"],
        markdown=payload,
        actor_type=actor_type,
        actor_id=actor_id,
        change_summary=change_summary,
        source_version_ids=source_version_ids,
        schema_ref=ACCOUNT_SCHEMA_REF,
        content_type="application/json",
        index_for_retrieval=False,
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into crm_accounts (
              context_id, tenant_id, name, domain, lifecycle_stage, owner, arr_cents,
              renewal_date, commercial_source, relationship_status, health_score,
              next_step, summary
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                context_id,
                tenant_id,
                commercial["name"],
                commercial.get("domain"),
                commercial.get("lifecycle_stage", "prospect"),
                commercial.get("owner"),
                int(commercial.get("arr_cents") or 0),
                commercial.get("renewal_date"),
                commercial_source,
                operational.get("relationship_status", "new"),
                operational.get("health_score"),
                operational.get("next_step", ""),
                operational.get("summary", ""),
            ),
        )
    return context_id


def patch_account(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    commercial: dict[str, Any] | None = None,
    operational: dict[str, Any] | None = None,
    narrative: str | None = None,
    actor_type: str = "human",
    actor_id: str = "api",
    change_summary: str = "Updated account",
    source_version_ids: list[UUID] | None = None,
    allow_commercial_override: bool = False,
    metadata_patch: dict[str, Any] | None = None,
    commercial_source: str | None = None,
) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """
            select commercial_source from crm_accounts
            where tenant_id = %s and context_id = %s
            for update
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError("account not found")

        if (
            row["commercial_source"] == "salesforce"
            and commercial
            and not allow_commercial_override
        ):
            raise CommercialFieldLockedError("commercial fields are managed by Salesforce")

    existing = _load_context_payload(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        schema_ref=ACCOUNT_SCHEMA_REF,
        projection_loader=_account_from_projection,
    )
    merged_commercial = {**existing["commercial"], **(commercial or {})}
    merged_operational = {**existing["operational"], **(operational or {})}
    merged_narrative = narrative if narrative is not None else existing["narrative"]

    payload = _serialize_payload(
        schema_ref=ACCOUNT_SCHEMA_REF,
        commercial=merged_commercial,
        operational=merged_operational,
        narrative=merged_narrative,
    )
    version_id = commit.commit_document(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        markdown=payload,
        actor_type=actor_type,
        actor_id=actor_id,
        change_summary=change_summary,
        source_version_ids=source_version_ids,
        content_type="application/json",
        metadata_patch=metadata_patch,
    )

    effective_source = commercial_source
    if effective_source is None and allow_commercial_override and commercial:
        effective_source = "salesforce"

    with conn.cursor() as cur:
        cur.execute(
            """
            update crm_accounts set
              name = %s,
              domain = %s,
              lifecycle_stage = %s,
              owner = %s,
              arr_cents = %s,
              renewal_date = %s,
              relationship_status = %s,
              health_score = %s,
              next_step = %s,
              summary = %s,
              commercial_source = coalesce(%s, commercial_source),
              updated_at = now()
            where tenant_id = %s and context_id = %s
            """,
            (
                merged_commercial["name"],
                merged_commercial.get("domain"),
                merged_commercial.get("lifecycle_stage", "prospect"),
                merged_commercial.get("owner"),
                int(merged_commercial.get("arr_cents") or 0),
                merged_commercial.get("renewal_date"),
                merged_operational.get("relationship_status", "new"),
                merged_operational.get("health_score"),
                merged_operational.get("next_step", ""),
                merged_operational.get("summary", ""),
                effective_source,
                tenant_id,
                context_id,
            ),
        )
        cur.execute(
            "update contexts set title = %s where tenant_id = %s and id = %s",
            (merged_commercial["name"], tenant_id, context_id),
        )
    return version_id


def create_opportunity(
    conn,
    *,
    tenant_id: UUID,
    data: dict[str, Any],
    actor_type: str = "human",
    actor_id: str = "api",
    commercial_source: str = "aiorg",
    change_summary: str = "Created opportunity",
    source_version_ids: list[UUID] | None = None,
) -> UUID:
    commercial, operational, narrative = _split_opportunity_data(data)
    account_id = commercial["account_context_id"]
    if isinstance(account_id, str):
        account_id = UUID(account_id)
        commercial["account_context_id"] = account_id
    _ensure_account_exists(conn, tenant_id=tenant_id, account_context_id=account_id)

    is_won = bool(commercial.get("is_won", False))
    is_closed = bool(commercial.get("is_closed", False))
    if is_won and not is_closed:
        raise ValueError("is_won requires is_closed")

    collections = ensure_crm_collections(conn, tenant_id)
    doc_path = f"{OPPORTUNITIES_PATH}/{uuid7()}"
    payload = _serialize_payload(
        schema_ref=OPPORTUNITY_SCHEMA_REF,
        commercial=commercial,
        operational=operational,
        narrative=narrative,
    )
    context_id, _version_id = commit.create_collection_child_document(
        conn,
        tenant_id=tenant_id,
        parent_collection_id=collections["opportunities"],
        path=doc_path,
        title=commercial["name"],
        markdown=payload,
        actor_type=actor_type,
        actor_id=actor_id,
        change_summary=change_summary,
        source_version_ids=source_version_ids,
        schema_ref=OPPORTUNITY_SCHEMA_REF,
        content_type="application/json",
        index_for_retrieval=False,
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into crm_opportunities (
              context_id, tenant_id, account_context_id, name, stage, amount_cents,
              probability_pct, close_date, is_closed, is_won, owner, commercial_source,
              qualification_framework, qualification_summary, next_step, blockers
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                context_id,
                tenant_id,
                account_id,
                commercial["name"],
                commercial.get("stage", "discovery"),
                int(commercial.get("amount_cents") or 0),
                int(commercial.get("probability_pct") or 0),
                commercial.get("close_date"),
                is_closed,
                is_won,
                commercial.get("owner"),
                commercial_source,
                operational.get("qualification_framework"),
                operational.get("qualification_summary", ""),
                operational.get("next_step", ""),
                operational.get("blockers", ""),
            ),
        )
    return context_id


def patch_opportunity(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    commercial: dict[str, Any] | None = None,
    operational: dict[str, Any] | None = None,
    narrative: str | None = None,
    actor_type: str = "human",
    actor_id: str = "api",
    change_summary: str = "Updated opportunity",
    source_version_ids: list[UUID] | None = None,
    allow_commercial_override: bool = False,
    metadata_patch: dict[str, Any] | None = None,
    commercial_source: str | None = None,
) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """
            select commercial_source from crm_opportunities
            where tenant_id = %s and context_id = %s
            for update
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError("opportunity not found")
        if (
            row["commercial_source"] == "salesforce"
            and commercial
            and not allow_commercial_override
        ):
            raise CommercialFieldLockedError("commercial fields are managed by Salesforce")

    existing = _load_context_payload(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        schema_ref=OPPORTUNITY_SCHEMA_REF,
        projection_loader=_opportunity_from_projection,
    )
    merged_commercial = {**existing["commercial"], **(commercial or {})}
    merged_operational = {**existing["operational"], **(operational or {})}
    merged_narrative = narrative if narrative is not None else existing["narrative"]

    account_id = merged_commercial.get("account_context_id")
    if isinstance(account_id, str):
        account_id = UUID(account_id)
        merged_commercial["account_context_id"] = account_id
    if account_id:
        _ensure_account_exists(conn, tenant_id=tenant_id, account_context_id=account_id)

    is_won = bool(merged_commercial.get("is_won", False))
    is_closed = bool(merged_commercial.get("is_closed", False))
    if is_won and not is_closed:
        raise ValueError("is_won requires is_closed")

    payload = _serialize_payload(
        schema_ref=OPPORTUNITY_SCHEMA_REF,
        commercial=merged_commercial,
        operational=merged_operational,
        narrative=merged_narrative,
    )
    version_id = commit.commit_document(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        markdown=payload,
        actor_type=actor_type,
        actor_id=actor_id,
        change_summary=change_summary,
        source_version_ids=source_version_ids,
        content_type="application/json",
        metadata_patch=metadata_patch,
    )

    effective_source = commercial_source
    if effective_source is None and allow_commercial_override and commercial:
        effective_source = "salesforce"

    with conn.cursor() as cur:
        cur.execute(
            """
            update crm_opportunities set
              account_context_id = %s,
              name = %s,
              stage = %s,
              amount_cents = %s,
              probability_pct = %s,
              close_date = %s,
              is_closed = %s,
              is_won = %s,
              owner = %s,
              qualification_framework = %s,
              qualification_summary = %s,
              next_step = %s,
              blockers = %s,
              commercial_source = coalesce(%s, commercial_source),
              updated_at = now()
            where tenant_id = %s and context_id = %s
            """,
            (
                merged_commercial["account_context_id"],
                merged_commercial["name"],
                merged_commercial.get("stage", "discovery"),
                int(merged_commercial.get("amount_cents") or 0),
                int(merged_commercial.get("probability_pct") or 0),
                merged_commercial.get("close_date"),
                is_closed,
                is_won,
                merged_commercial.get("owner"),
                merged_operational.get("qualification_framework"),
                merged_operational.get("qualification_summary", ""),
                merged_operational.get("next_step", ""),
                merged_operational.get("blockers", ""),
                effective_source,
                tenant_id,
                context_id,
            ),
        )
        cur.execute(
            "update contexts set title = %s where tenant_id = %s and id = %s",
            (merged_commercial["name"], tenant_id, context_id),
        )
    return version_id


def create_contact(
    conn,
    *,
    tenant_id: UUID,
    data: dict[str, Any],
    actor_type: str = "human",
    actor_id: str = "api",
    commercial_source: str = "aiorg",
    change_summary: str = "Created contact",
    source_version_ids: list[UUID] | None = None,
) -> UUID:
    commercial, operational, narrative = _split_contact_data(data)
    account_id = commercial["account_context_id"]
    if isinstance(account_id, str):
        account_id = UUID(account_id)
        commercial["account_context_id"] = account_id
    _ensure_account_exists(conn, tenant_id=tenant_id, account_context_id=account_id)

    collections = ensure_crm_collections(conn, tenant_id)
    doc_path = f"{CONTACTS_PATH}/{uuid7()}"
    payload = _serialize_payload(
        schema_ref=CONTACT_SCHEMA_REF,
        commercial=commercial,
        operational=operational,
        narrative=narrative,
    )
    context_id, _version_id = commit.create_collection_child_document(
        conn,
        tenant_id=tenant_id,
        parent_collection_id=collections["contacts"],
        path=doc_path,
        title=commercial["full_name"],
        markdown=payload,
        actor_type=actor_type,
        actor_id=actor_id,
        change_summary=change_summary,
        source_version_ids=source_version_ids,
        schema_ref=CONTACT_SCHEMA_REF,
        content_type="application/json",
        index_for_retrieval=False,
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into crm_contacts (
              context_id, tenant_id, account_context_id, full_name, email, title, phone,
              role, sentiment, commercial_source
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                context_id,
                tenant_id,
                account_id,
                commercial["full_name"],
                commercial.get("email"),
                commercial.get("title"),
                commercial.get("phone"),
                operational.get("role", ""),
                operational.get("sentiment", ""),
                commercial_source,
            ),
        )
    return context_id


def link_context_entity(
    conn,
    *,
    tenant_id: UUID,
    source_context_id: UUID,
    entity_context_id: UUID,
    entity_kind: str,
    link_kind: str,
    created_by: str,
    confidence: float | None = None,
    source_version_id: UUID | None = None,
    note: str = "",
) -> dict[str, Any]:
    if entity_kind not in ("account", "opportunity"):
        raise ValueError("entity_kind must be account or opportunity")

    with conn.cursor() as cur:
        cur.execute(
            "select 1 from contexts where tenant_id = %s and id = %s",
            (tenant_id, source_context_id),
        )
        if not cur.fetchone():
            raise ValueError("source context not found")
        cur.execute(
            "select 1 from contexts where tenant_id = %s and id = %s",
            (tenant_id, entity_context_id),
        )
        if not cur.fetchone():
            raise ValueError("entity context not found")

        if entity_kind == "account":
            cur.execute(
                "select 1 from crm_accounts where tenant_id = %s and context_id = %s",
                (tenant_id, entity_context_id),
            )
        else:
            cur.execute(
                "select 1 from crm_opportunities where tenant_id = %s and context_id = %s",
                (tenant_id, entity_context_id),
            )
        if not cur.fetchone():
            raise ValueError(f"{entity_kind} not found")

        link_id = uuid7()
        cur.execute(
            """
            insert into context_entity_links (
              id, tenant_id, source_context_id, entity_context_id, entity_kind,
              link_kind, confidence, source_version_id, note, created_by
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (tenant_id, source_context_id, entity_context_id, link_kind)
            do update set
              confidence = excluded.confidence,
              source_version_id = excluded.source_version_id,
              note = excluded.note
            returning *
            """,
            (
                link_id,
                tenant_id,
                source_context_id,
                entity_context_id,
                entity_kind,
                link_kind,
                confidence,
                source_version_id,
                note,
                created_by,
            ),
        )
        row = cur.fetchone()
    return jsonable(dict(row))


def sync_salesforce_batch(
    conn,
    *,
    tenant_id: UUID,
    accounts: list[dict[str, Any]] | None = None,
    opportunities: list[dict[str, Any]] | None = None,
    connection_id: UUID | None = None,
    actor_id: str = "salesforce-sync",
) -> dict[str, Any]:
    if connection_id is None:
        connection_id = _ensure_salesforce_connection(conn, tenant_id)

    account_ids: list[str] = []
    opportunity_ids: list[str] = []

    for item in accounts or []:
        external_id = item["external_id"]
        existing = _lookup_external_context(
            conn,
            tenant_id=tenant_id,
            connection_id=connection_id,
            external_type="account",
            external_id=external_id,
        )
        commercial = {
            "name": item["name"],
            "domain": item.get("domain"),
            "lifecycle_stage": item.get("lifecycle_stage", "prospect"),
            "owner": item.get("owner"),
            "arr_cents": item.get("arr_cents", 0),
            "renewal_date": item.get("renewal_date"),
        }
        if existing:
            version_id = patch_account(
                conn,
                tenant_id=tenant_id,
                context_id=existing,
                commercial=commercial,
                actor_type="connector",
                actor_id=actor_id,
                change_summary="Salesforce account sync",
                allow_commercial_override=True,
                metadata_patch={"sync_origin": "salesforce"},
                commercial_source="salesforce",
            )
            context_id = existing
        else:
            context_id = create_account(
                conn,
                tenant_id=tenant_id,
                data={"commercial": commercial},
                actor_type="connector",
                actor_id=actor_id,
                commercial_source="salesforce",
                change_summary="Salesforce account import",
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select id from context_versions where context_id = %s order by version_num desc limit 1",
                    (context_id,),
                )
                version_id = cur.fetchone()["id"]
            _upsert_external_link(
                conn,
                tenant_id=tenant_id,
                connection_id=connection_id,
                context_id=context_id,
                external_type="account",
                external_id=external_id,
                version_id=version_id,
            )
        if existing:
            _upsert_external_link(
                conn,
                tenant_id=tenant_id,
                connection_id=connection_id,
                context_id=context_id,
                external_type="account",
                external_id=external_id,
                version_id=version_id,
            )
        account_ids.append(str(context_id))

    for item in opportunities or []:
        external_id = item["external_id"]
        account_context_id = item.get("account_context_id")
        if not account_context_id and item.get("account_external_id"):
            account_context_id = _lookup_external_context(
                conn,
                tenant_id=tenant_id,
                connection_id=connection_id,
                external_type="account",
                external_id=item["account_external_id"],
            )
        if not account_context_id:
            raise ValueError("account not found for opportunity sync")
        if isinstance(account_context_id, str):
            account_context_id = UUID(account_context_id)

        existing = _lookup_external_context(
            conn,
            tenant_id=tenant_id,
            connection_id=connection_id,
            external_type="opportunity",
            external_id=external_id,
        )
        commercial = {
            "account_context_id": account_context_id,
            "name": item["name"],
            "stage": item.get("stage", "discovery"),
            "amount_cents": item.get("amount_cents", 0),
            "probability_pct": item.get("probability_pct", 0),
            "close_date": item.get("close_date"),
            "is_closed": bool(item.get("is_closed", False)),
            "is_won": bool(item.get("is_won", False)),
            "owner": item.get("owner"),
        }
        if commercial["is_won"] and not commercial["is_closed"]:
            commercial["is_closed"] = True

        if existing:
            version_id = patch_opportunity(
                conn,
                tenant_id=tenant_id,
                context_id=existing,
                commercial=commercial,
                actor_type="connector",
                actor_id=actor_id,
                change_summary="Salesforce opportunity sync",
                allow_commercial_override=True,
                metadata_patch={"sync_origin": "salesforce"},
                commercial_source="salesforce",
            )
            context_id = existing
        else:
            context_id = create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={"commercial": commercial},
                actor_type="connector",
                actor_id=actor_id,
                commercial_source="salesforce",
                change_summary="Salesforce opportunity import",
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select id from context_versions where context_id = %s order by version_num desc limit 1",
                    (context_id,),
                )
                version_id = cur.fetchone()["id"]
            _upsert_external_link(
                conn,
                tenant_id=tenant_id,
                connection_id=connection_id,
                context_id=context_id,
                external_type="opportunity",
                external_id=external_id,
                version_id=version_id,
            )
        if existing:
            _upsert_external_link(
                conn,
                tenant_id=tenant_id,
                connection_id=connection_id,
                context_id=context_id,
                external_type="opportunity",
                external_id=external_id,
                version_id=version_id,
            )
        opportunity_ids.append(str(context_id))

    return {
        "accounts_synced": len(account_ids),
        "opportunities_synced": len(opportunity_ids),
        "account_ids": account_ids,
        "opportunity_ids": opportunity_ids,
    }


def _account_row_with_metrics(
    conn, *, tenant_id: UUID, account_row: dict[str, Any]
) -> dict[str, Any]:
    context_id = account_row["context_id"]
    with conn.cursor() as cur:
        cur.execute(
            """
            select
              coalesce(sum(amount_cents), 0) as open_pipeline_cents,
              coalesce(sum((amount_cents * probability_pct) / 100), 0) as weighted_pipeline_cents,
              count(*)::int as open_opportunity_count
            from crm_opportunities
            where tenant_id = %s and account_context_id = %s and not is_closed
            """,
            (tenant_id, context_id),
        )
        opp_stats = cur.fetchone()
        cur.execute(
            "select count(*)::int as n from crm_contacts where tenant_id = %s and account_context_id = %s",
            (tenant_id, context_id),
        )
        contact_count = cur.fetchone()["n"]

    out = jsonable(dict(account_row))
    out["open_pipeline_cents"] = int(opp_stats["open_pipeline_cents"])
    out["weighted_pipeline_cents"] = int(opp_stats["weighted_pipeline_cents"])
    out["open_opportunity_count"] = int(opp_stats["open_opportunity_count"])
    out["contact_count"] = int(contact_count)
    return out


_CRM_COLLECTION_PATHS: dict[str, str] = {
    "accounts": ACCOUNTS_PATH,
    "opportunities": OPPORTUNITIES_PATH,
    "contacts": CONTACTS_PATH,
}


def require_crm_permission(
    conn,
    *,
    auth: AuthContext,
    collection: str = "accounts",
    required: str = "view",
) -> None:
    from aiorg import nodes

    path = _CRM_COLLECTION_PATHS.get(collection)
    if path is None:
        raise ValueError(f"unknown CRM collection: {collection}")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, department
            from contexts
            where tenant_id = %s and path = %s and parent_context_id is null
            """,
            (auth.tenant_id, path),
        )
        row = cur.fetchone()

    if row:
        effective = nodes.resolve_node_permission(
            conn,
            auth=auth,
            department=row["department"],
            context_id=row["id"],
        )
    else:
        swimlanes = nodes.resolve_swimlane_permissions(conn, auth=auth)
        effective = swimlanes.get(
            "sales",
            "admin" if auth.is_admin else "minimum",
        )
    nodes.require_permission(effective, required)


def list_accounts(conn, *, tenant_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.*, c.path
            from crm_accounts a
            join contexts c on c.id = a.context_id and c.tenant_id = a.tenant_id
            where a.tenant_id = %s
            order by a.name
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()

    accounts = [_account_row_with_metrics(conn, tenant_id=tenant_id, account_row=row) for row in rows]

    total_arr = sum(int(a.get("arr_cents") or 0) for a in accounts)
    open_pipeline = sum(int(a.get("open_pipeline_cents") or 0) for a in accounts)
    weighted = sum(int(a.get("weighted_pipeline_cents") or 0) for a in accounts)
    open_opp_count = sum(int(a.get("open_opportunity_count") or 0) for a in accounts)

    return {
        "accounts": accounts,
        "totals": {
            "total_arr_cents": total_arr,
            "open_pipeline_cents": open_pipeline,
            "weighted_pipeline_cents": weighted,
            "account_count": len(accounts),
            "open_opportunity_count": open_opp_count,
        },
    }


def _enrich_with_narrative(
    conn, *, tenant_id: UUID, context_id: UUID, schema_ref: str, loader, row: dict[str, Any]
) -> dict[str, Any]:
    payload = _load_context_payload(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        schema_ref=schema_ref,
        projection_loader=loader,
    )
    out = jsonable(dict(row))
    out["narrative"] = payload.get("narrative") or ""
    out["commercial"] = jsonable(payload.get("commercial") or {})
    out["operational"] = jsonable(payload.get("operational") or {})
    return out


def get_account_detail(conn, *, tenant_id: UUID, context_id: UUID) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.*, c.path
            from crm_accounts a
            join contexts c on c.id = a.context_id and c.tenant_id = a.tenant_id
            where a.tenant_id = %s and a.context_id = %s
            """,
            (tenant_id, context_id),
        )
        account_row = cur.fetchone()
        if not account_row:
            return None

        cur.execute(
            "select * from crm_opportunities where tenant_id = %s and account_context_id = %s order by name",
            (tenant_id, context_id),
        )
        opportunity_rows = cur.fetchall()

        cur.execute(
            "select * from crm_contacts where tenant_id = %s and account_context_id = %s order by full_name",
            (tenant_id, context_id),
        )
        contact_rows = cur.fetchall()

        cur.execute(
            """
            select cv.id, cv.version_num, cv.actor_type, cv.actor_id, cv.change_summary, cv.created_at
            from context_versions cv
            where cv.tenant_id = %s and cv.context_id = %s
            order by cv.version_num desc
            limit 20
            """,
            (tenant_id, context_id),
        )
        versions = [jsonable(dict(v)) for v in cur.fetchall()]

        cur.execute(
            """
            select cel.*, c.title as source_title, c.path as source_path
            from context_entity_links cel
            join contexts c on c.id = cel.source_context_id and c.tenant_id = cel.tenant_id
            where cel.tenant_id = %s and cel.entity_context_id = %s
            order by cel.created_at desc
            """,
            (tenant_id, context_id),
        )
        revenue_links = [jsonable(dict(r)) for r in cur.fetchall()]

    account = _account_row_with_metrics(
        conn, tenant_id=tenant_id, account_row=dict(account_row)
    )
    payload = _load_context_payload(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        schema_ref=ACCOUNT_SCHEMA_REF,
        projection_loader=_account_from_projection,
    )
    account["narrative"] = payload.get("narrative") or ""
    account["commercial"] = jsonable(payload.get("commercial") or {})
    account["operational"] = jsonable(payload.get("operational") or {})
    opportunities = [
        _enrich_with_narrative(
            conn,
            tenant_id=tenant_id,
            context_id=row["context_id"],
            schema_ref=OPPORTUNITY_SCHEMA_REF,
            loader=_opportunity_from_projection,
            row=row,
        )
        for row in opportunity_rows
    ]
    contacts = [jsonable(dict(r)) for r in contact_rows]

    return {
        "account": account,
        "opportunities": opportunities,
        "contacts": contacts,
        "versions": versions,
        "revenue_links": revenue_links,
    }


def get_opportunity_detail(conn, *, tenant_id: UUID, context_id: UUID) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select
              o.*,
              a.name as account_name,
              c.title,
              c.path,
              c.current_version_id,
              c.updated_at
            from crm_opportunities o
            join crm_accounts a
              on a.tenant_id = o.tenant_id
             and a.context_id = o.account_context_id
            join contexts c
              on c.tenant_id = o.tenant_id
             and c.id = o.context_id
            where o.tenant_id = %s and o.context_id = %s
            """,
            (tenant_id, context_id),
        )
        opportunity_row = cur.fetchone()
        if not opportunity_row:
            return None

        cur.execute(
            """
            select cel.*, c.title as source_title, c.path as source_path
            from context_entity_links cel
            join contexts c
              on c.id = cel.source_context_id
             and c.tenant_id = cel.tenant_id
            where cel.tenant_id = %s
              and cel.entity_kind = 'opportunity'
              and cel.entity_context_id = %s
            order by cel.created_at desc
            """,
            (tenant_id, context_id),
        )
        linked_contexts = [jsonable(dict(r)) for r in cur.fetchall()]

    detail = _enrich_with_narrative(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        schema_ref=OPPORTUNITY_SCHEMA_REF,
        loader=_opportunity_from_projection,
        row=dict(opportunity_row),
    )
    detail["linked_contexts"] = linked_contexts
    return detail


def list_opportunities(
    conn, *, tenant_id: UUID, account_context_id: UUID | None = None
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        if account_context_id:
            cur.execute(
                """
                select * from crm_opportunities
                where tenant_id = %s and account_context_id = %s
                order by name
                """,
                (tenant_id, account_context_id),
            )
        else:
            cur.execute(
                "select * from crm_opportunities where tenant_id = %s order by name",
                (tenant_id,),
            )
        rows = cur.fetchall()
    return [jsonable(dict(r)) for r in rows]


def list_contacts(
    conn, *, tenant_id: UUID, account_context_id: UUID | None = None
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        if account_context_id:
            cur.execute(
                """
                select * from crm_contacts
                where tenant_id = %s and account_context_id = %s
                order by full_name
                """,
                (tenant_id, account_context_id),
            )
        else:
            cur.execute(
                "select * from crm_contacts where tenant_id = %s order by full_name",
                (tenant_id,),
            )
        rows = cur.fetchall()
    return [jsonable(dict(r)) for r in rows]


def compute_revenue_impact(
    conn, *, tenant_id: UUID, source_context_id: UUID | None = None
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            with sources as (
              select distinct cel.source_context_id
              from context_entity_links cel
              where cel.tenant_id = %s
                and (%s::uuid is null or cel.source_context_id = %s::uuid)
            ),
            direct_account_links as (
              select distinct s.source_context_id, cel.entity_context_id as account_context_id
              from sources s
              join context_entity_links cel
                on cel.tenant_id = %s
               and cel.source_context_id = s.source_context_id
               and cel.entity_kind = 'account'
            ),
            direct_opportunity_links as (
              select distinct s.source_context_id, cel.entity_context_id as opportunity_context_id
              from sources s
              join context_entity_links cel
                on cel.tenant_id = %s
               and cel.source_context_id = s.source_context_id
               and cel.entity_kind = 'opportunity'
            ),
            distinct_accounts as (
              select dal.source_context_id, a.context_id,
                     case
                       when a.lifecycle_stage = 'customer' or a.arr_cents > 0 then a.arr_cents
                       else 0
                     end as arr_cents
              from direct_account_links dal
              join crm_accounts a
                on a.tenant_id = %s
               and a.context_id = dal.account_context_id
            ),
            linked_open_opps as (
              select distinct dal.source_context_id, o.context_id as opportunity_context_id,
                     o.amount_cents, o.probability_pct
              from direct_account_links dal
              join crm_opportunities o
                on o.tenant_id = %s
               and o.account_context_id = dal.account_context_id
               and not o.is_closed
              union
              select distinct dol.source_context_id, o.context_id as opportunity_context_id,
                     o.amount_cents, o.probability_pct
              from direct_opportunity_links dol
              join crm_opportunities o
                on o.tenant_id = %s
               and o.context_id = dol.opportunity_context_id
               and not o.is_closed
            ),
            arr_totals as (
              select source_context_id,
                     coalesce(sum(arr_cents), 0)::bigint as arr_at_risk_cents,
                     count(distinct context_id)::int as account_count,
                     array_agg(distinct context_id) as account_ids
              from distinct_accounts
              group by source_context_id
            ),
            pipeline_totals as (
              select source_context_id,
                     coalesce(sum(amount_cents), 0)::bigint as open_pipeline_cents,
                     coalesce(sum((amount_cents * probability_pct) / 100), 0)::bigint
                       as weighted_pipeline_cents,
                     count(distinct opportunity_context_id)::int as opportunity_count,
                     array_agg(distinct opportunity_context_id) as opportunity_ids
              from linked_open_opps
              group by source_context_id
            )
            select
              s.source_context_id,
              c.title as source_title,
              c.path as source_path,
              coalesce(arr.arr_at_risk_cents, 0) as arr_at_risk_cents,
              coalesce(p.open_pipeline_cents, 0) as open_pipeline_cents,
              coalesce(p.weighted_pipeline_cents, 0) as weighted_pipeline_cents,
              coalesce(arr.account_count, 0) as account_count,
              coalesce(p.opportunity_count, 0) as opportunity_count,
              coalesce(arr.account_ids, '{}') as account_ids,
              coalesce(p.opportunity_ids, '{}') as opportunity_ids
            from sources s
            join contexts c
              on c.tenant_id = %s and c.id = s.source_context_id
            left join arr_totals arr on arr.source_context_id = s.source_context_id
            left join pipeline_totals p on p.source_context_id = s.source_context_id
            order by (
              coalesce(arr.arr_at_risk_cents, 0) + coalesce(p.weighted_pipeline_cents, 0)
            ) desc, s.source_context_id
            """,
            (
                tenant_id,
                source_context_id,
                source_context_id,
                tenant_id,
                tenant_id,
                tenant_id,
                tenant_id,
                tenant_id,
                tenant_id,
            ),
        )
        rows = cur.fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = jsonable(dict(row))
        item["account_ids"] = [str(x) for x in (row["account_ids"] or [])]
        item["opportunity_ids"] = [str(x) for x in (row["opportunity_ids"] or [])]
        results.append(item)
    return results