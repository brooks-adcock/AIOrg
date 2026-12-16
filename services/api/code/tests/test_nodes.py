from __future__ import annotations

from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import db
from aiorg.seed import TENANT_SLUG, seed_dogfood
from app import create_app


def _admin_headers() -> dict[str, str]:
    return {"X-Tenant-Slug": TENANT_SLUG, "X-Dev-User-Id": "dev-admin"}


def _group_headers(group_slug: str, user_id: str = "group-user") -> dict[str, str]:
    return {
        "X-Tenant-Slug": TENANT_SLUG,
        "X-Dev-User-Id": user_id,
        "X-Dev-Group-Slug": group_slug,
    }


def test_specialist_consolidation_and_llm_internet_toggle() -> None:
    seed_dogfood()
    client = TestClient(create_app())
    headers = _admin_headers()

    graph_resp = client.get("/v1/graph", headers=headers)
    assert graph_resp.status_code == 200
    nodes = graph_resp.json()["nodes"]

    specialists = {n["slug"] for n in nodes if n.get("kind") == "agent-specialist"}
    assert specialists == {"inbound-sdr", "in-app-ai-support", "agent-supervisor"}

    comp = next(n for n in nodes if n.get("slug") == "competitive-researcher")
    assert comp["kind"] == "agent-llm"

    detail_resp = client.get(f"/v1/agents/{comp['id']}", headers=headers)
    assert detail_resp.status_code == 200, detail_resp.text
    detail = detail_resp.json()
    assert detail["executor_kind"] == "llm"
    assert detail["configure"]["allow_internet_access"] is True
    assert detail["configure"]["template_ref"] == "competitive-researcher-default"
    assert detail["configure"]["read_only"] is False

    # Agent Supervisor has read_only=True in Configure
    sup = next(n for n in nodes if n.get("slug") == "agent-supervisor")
    sup_detail = client.get(f"/v1/agents/{sup['id']}", headers=headers).json()
    assert sup_detail["configure"]["read_only"] is True

    # Catalogs (/v1/models and /v1/templates)
    models_resp = client.get("/v1/models", headers=headers)
    assert models_resp.status_code == 200
    assert any(m["id"] == "claude-sonnet-4-6" for m in models_resp.json()["models"])

    tpl_resp = client.get(
        "/v1/templates",
        params={"target_connector_type": "cursor"},
        headers=headers,
    )
    assert tpl_resp.status_code == 200
    assert any(t["slug"] == "engineering-manager-cursor" for t in tpl_resp.json()["templates"])


def test_rbac_swimlane_and_node_override() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    admin_headers = _admin_headers()

    # Check /v1/rbac/me and /v1/rbac/groups
    me_resp = client.get("/v1/rbac/me", headers=admin_headers)
    assert me_resp.status_code == 200
    assert me_resp.json()["is_admin"] is True

    groups_resp = client.get("/v1/rbac/groups", headers=admin_headers)
    assert groups_resp.status_code == 200
    groups = groups_resp.json()["groups"]
    sales_group = next(g for g in groups if g["slug"] == "sales")
    sales_group_id = sales_group["id"]

    # Find Competitive Researcher (marketing department: sales group has swimlane 'view' by default)
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from agents where tenant_id = %s and slug = 'competitive-researcher'",
                (tenant_id,),
            )
            comp_id = str(cur.fetchone()["id"])

    sales_headers = _group_headers("sales")
    # Default swimlane permission for 'sales' group on 'marketing' node is 'view'
    view_resp = client.get(f"/v1/agents/{comp_id}", headers=sales_headers)
    assert view_resp.status_code == 200
    assert view_resp.json()["effective_permission"] == "view"
    # Cannot PATCH at 'view'
    assert (
        client.patch(
            f"/v1/agents/{comp_id}",
            headers=sales_headers,
            json={"description": "Blocked edit"},
        ).status_code
        == 403
    )

    # Override node permission for 'sales' group on Competitive Researcher to 'minimum'
    override_min = client.put(
        f"/v1/agents/{comp_id}/access",
        headers=admin_headers,
        json={"overrides": [{"group_id": sales_group_id, "permission_level": "minimum"}]},
    )
    assert override_min.status_code == 200, override_min.text

    # At 'minimum', GET /v1/agents/{id} returns 403 and GET /v1/graph redacts internal fields
    assert client.get(f"/v1/agents/{comp_id}", headers=sales_headers).status_code == 403
    graph_min = client.get("/v1/graph", headers=sales_headers).json()["nodes"]
    comp_card = next(n for n in graph_min if n["id"] == comp_id)
    assert comp_card["effective_permission"] == "minimum"
    assert "description" not in comp_card
    assert "subtitle" not in comp_card
    assert "open_flag_count" not in comp_card
    assert "status" not in comp_card

    # Override node permission for 'sales' group on Competitive Researcher to 'edit'
    override_edit = client.put(
        f"/v1/agents/{comp_id}/access",
        headers=admin_headers,
        json={"overrides": [{"group_id": sales_group_id, "permission_level": "edit"}]},
    )
    assert override_edit.status_code == 200
    patch_ok = client.patch(
        f"/v1/agents/{comp_id}",
        headers=sales_headers,
        json={"description": "Compares competitors using docs and strategy"},
    )
    assert patch_ok.status_code == 200
    assert patch_ok.json()["effective_permission"] == "edit"
    # Still cannot toggle is_enabled at 'edit' (requires 'admin')
    assert (
        client.patch(
            f"/v1/agents/{comp_id}",
            headers=sales_headers,
            json={"is_enabled": False},
        ).status_code
        == 403
    )

    # Clear node override so it falls back to swimlane 'view'
    clear_resp = client.put(
        f"/v1/agents/{comp_id}/access",
        headers=admin_headers,
        json={"overrides": [{"group_id": sales_group_id, "permission_level": None}]},
    )
    assert clear_resp.status_code == 200
    rules = clear_resp.json()["rules"]
    sales_rule = next(r for r in rules if r["group_id"] == sales_group_id)
    assert sales_rule["node_permission"] is None
    assert sales_rule["effective_permission"] == "view"


def test_node_flags_create_and_address_lifecycle() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    admin_headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from agents where tenant_id = %s and slug = 'product-manager'",
                (tenant_id,),
            )
            pm_id = str(cur.fetchone()["id"])

    create_resp = client.post(
        "/v1/flags",
        headers=admin_headers,
        json={
            "agent_id": pm_id,
            "concern": "PRD template does not cite latest Positioning & Tone guidance.",
            "suggested_template_ref": None,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    flag = create_resp.json()
    flag_id = flag["id"]
    assert flag["agent_id"] == pm_id
    assert flag["addressed"] is False
    assert flag["addressed_by"] is None

    # Open flag count reflects on GET /v1/flags?addressed=false
    open_flags = client.get(
        "/v1/flags",
        params={"agent_id": pm_id, "addressed": False},
        headers=admin_headers,
    ).json()["flags"]
    assert any(f["id"] == flag_id for f in open_flags)

    # Mark addressed as product group editor
    prod_headers = _group_headers("product", user_id="pm-alice")
    patch_resp = client.patch(
        f"/v1/flags/{flag_id}",
        headers=prod_headers,
        json={"addressed": True},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    resolved = patch_resp.json()
    assert resolved["addressed"] is True
    assert resolved["addressed_by"] == "pm-alice"
    assert resolved["addressed_at"] is not None


def test_template_coedit_and_agent_version_revert() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from agents where tenant_id = %s and slug = 'engineering-manager'",
                (tenant_id,),
            )
            eng_mgr_id = str(cur.fetchone()["id"])

    before_versions = client.get(f"/v1/agents/{eng_mgr_id}/versions", headers=headers).json()["versions"]
    initial_count = len(before_versions)
    initial_active = next(v for v in before_versions if v["is_active"])

    # Co-edit returns a draft and does NOT create a new agent_version row
    coedit_resp = client.post(
        f"/v1/agents/{eng_mgr_id}/coedit",
        headers=headers,
        json={
            "template_slug": "engineering-manager-claude",
            "instruction": "Require strict unit test verification before opening a PR.",
            "current_prompt": "Initial prompt",
            "current_model": "claude-sonnet-4-6",
            "current_allow_internet_access": False,
        },
    )
    assert coedit_resp.status_code == 200, coedit_resp.text
    draft = coedit_resp.json()["draft"]
    assert draft["model"] == "claude-opus-4-6"
    assert draft["template_ref"] == "engineering-manager-claude"
    assert "unit test verification" in draft["prompt"].lower()

    after_coedit_versions = client.get(f"/v1/agents/{eng_mgr_id}/versions", headers=headers).json()["versions"]
    assert len(after_coedit_versions) == initial_count

    # Accepting the draft via POST /v1/agents/{id}/versions mints and activates a new version
    mint_resp = client.post(
        f"/v1/agents/{eng_mgr_id}/versions",
        headers=headers,
        json={
            "model": draft["model"],
            "prompt": draft["prompt"],
            "allow_internet_access": draft["allow_internet_access"],
            "template_ref": draft["template_ref"],
        },
    )
    assert mint_resp.status_code == 201, mint_resp.text
    minted = mint_resp.json()
    new_version_id = minted["agent_version_id"]
    assert minted["version_num"] == initial_active["version_num"] + 1

    # Inspect historical version snapshot including its connections
    snap_resp = client.get(
        f"/v1/agents/{eng_mgr_id}/versions/{new_version_id}",
        headers=headers,
    )
    assert snap_resp.status_code == 200, snap_resp.text
    snap = snap_resp.json()
    assert snap["prompt"] == draft["prompt"]
    assert len(snap["connections"]["inputs"]) >= 1

    # Revert back to initial_active version
    revert_resp = client.post(
        f"/v1/agents/{eng_mgr_id}/versions/{initial_active['id']}/revert",
        headers=headers,
    )
    assert revert_resp.status_code == 201, revert_resp.text
    reverted = revert_resp.json()
    assert reverted["reverted_to_version_id"] == initial_active["id"]
    assert reverted["version_num"] == minted["version_num"] + 1


def test_custom_agent_and_context_create_and_delete() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "delete from agents where tenant_id = %s and slug in ('custom-sec-reviewer', 'custom-upstream-caller')",
                (tenant_id,),
            )
            cur.execute(
                "delete from contexts where tenant_id = %s and path = 'engineering/custom-sec-notes'",
                (tenant_id,),
            )
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'engineering/stories'",
                (tenant_id,),
            )
            stories_id = str(cur.fetchone()["id"])
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'engineering/architecture-standards'",
                (tenant_id,),
            )
            guidance_id = str(cur.fetchone()["id"])
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'sales/sdr-enablement'",
                (tenant_id,),
            )
            owned_doc_id = str(cur.fetchone()["id"])

    # Create a custom document context node
    create_ctx = client.post(
        "/v1/contexts",
        headers=headers,
        json={
            "title": "Custom Security Notes",
            "path": "engineering/custom-sec-notes",
            "description": "Security audit notes produced by Custom Security Reviewer",
            "department": "engineering",
            "node_kind": "document",
            "properties": {"owner": "security", "classification": "internal"},
            "markdown": "# Custom Security Notes\n\nInitial audit baseline.",
            "x": 520.0,
            "y": 420.0,
        },
    )
    assert create_ctx.status_code == 201, create_ctx.text
    custom_ctx_id = create_ctx.json()["id"]
    assert create_ctx.json()["configure"]["properties"]["owner"] == "security"

    # Create target custom agent that reads from stories_id and writes to custom_ctx_id
    create_target = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "name": "Custom Security Reviewer",
            "slug": "custom-sec-reviewer",
            "description": "Audits stories against security standards",
            "department": "engineering",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "prompt": "Audit engineering stories for security issues.",
            "inputs": [
                {
                    "source_context_id": stories_id,
                    "slot_name": "stories",
                    "read_mode": "full_doc",
                    "triggers_run": True,
                }
            ],
            "outputs": [{"target_context_id": custom_ctx_id, "slot_name": "notes"}],
            "x": 640.0,
            "y": 420.0,
        },
    )
    assert create_target.status_code == 201, create_target.text
    target_agent_id = create_target.json()["id"]
    target_v1 = create_target.json()["configure"]["version_num"]

    # Deleting custom_ctx_id detaches target_agent_id's output edge by minting a new agent_version
    del_ctx = client.delete(f"/v1/contexts/{custom_ctx_id}", headers=headers)
    assert del_ctx.status_code == 200, del_ctx.text
    assert del_ctx.json()["deleted_context_id"] == custom_ctx_id
    assert client.get(f"/v1/contexts/{custom_ctx_id}", headers=headers).status_code == 404

    target_after_ctx_del = client.get(f"/v1/agents/{target_agent_id}", headers=headers).json()
    assert target_after_ctx_del["configure"]["version_num"] == target_v1 + 1
    assert target_after_ctx_del["connections"]["outputs"] == []

    # Create upstream custom agent that outputs to target_agent_id
    create_upstream = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "name": "Custom Upstream Caller",
            "slug": "custom-upstream-caller",
            "description": "Dispatches work to Custom Security Reviewer",
            "department": "engineering",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "prompt": "Send work to Custom Security Reviewer.",
            "inputs": [],
            "outputs": [{"target_agent_id": target_agent_id, "slot_name": "reviewer"}],
        },
    )
    assert create_upstream.status_code == 201, create_upstream.text
    upstream_agent_id = create_upstream.json()["id"]
    upstream_v1 = create_upstream.json()["configure"]["version_num"]

    # Validate connection rules on PUT /v1/agents/{id}/connections:
    # 1) Writing to a guidance context -> 400 Bad Request
    bad_guidance = client.put(
        f"/v1/agents/{target_agent_id}/connections",
        headers=headers,
        json={
            "inputs": [],
            "outputs": [{"target_context_id": guidance_id, "slot_name": "illegal"}],
        },
    )
    assert bad_guidance.status_code == 400

    # 2) Writing to a document context already owned by another agent -> 409 Conflict
    conflict_doc = client.put(
        f"/v1/agents/{target_agent_id}/connections",
        headers=headers,
        json={
            "inputs": [],
            "outputs": [{"target_context_id": owned_doc_id, "slot_name": "conflict"}],
        },
    )
    assert conflict_doc.status_code == 409

    # 3) Creating a cycle (target_agent -> upstream_agent when upstream_agent -> target_agent) -> 400 Bad Request
    cycle_resp = client.put(
        f"/v1/agents/{target_agent_id}/connections",
        headers=headers,
        json={
            "inputs": [],
            "outputs": [{"target_agent_id": upstream_agent_id, "slot_name": "cycle"}],
        },
    )
    assert cycle_resp.status_code == 400

    # Deleting target_agent_id detaches the upstream agent's output edge by minting a new agent_version
    del_resp = client.delete(f"/v1/agents/{target_agent_id}", headers=headers)
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json()["deleted_agent_id"] == target_agent_id

    upstream_after = client.get(f"/v1/agents/{upstream_agent_id}", headers=headers).json()
    assert upstream_after["configure"]["version_num"] == upstream_v1 + 1
    assert upstream_after["connections"]["outputs"] == []

    # Clean up upstream custom agent
    assert client.delete(f"/v1/agents/{upstream_agent_id}", headers=headers).status_code == 200


def test_agent_and_context_connections_direction() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'raw/prospect-calls'",
                (tenant_id,),
            )
            calls_id = str(cur.fetchone()["id"])
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'engineering/architecture-standards'",
                (tenant_id,),
            )
            arch_id = str(cur.fetchone()["id"])
            cur.execute(
                "select id from agents where tenant_id = %s and slug = 'competitive-researcher'",
                (tenant_id,),
            )
            comp_id = str(cur.fetchone()["id"])

    # Account & Prospect Conversations: inputs = writers (Inbound SDR, In-App AI Support, Gong Pull), outputs = readers (CX Ear, Product Ear, Account Ear)
    calls_detail = client.get(f"/v1/contexts/{calls_id}", headers=headers).json()
    writer_titles = {item["title"] for item in calls_detail["connections"]["inputs"]}
    reader_titles = {item["title"] for item in calls_detail["connections"]["outputs"]}
    assert {"Inbound SDR", "In-App AI Support", "Gong Pull"} <= writer_titles
    assert {"CX Ear", "Product Ear", "Account Ear"} <= reader_titles

    # Guidance context: inputs == [], outputs has Engineering Planning
    arch_detail = client.get(f"/v1/contexts/{arch_id}", headers=headers).json()
    assert arch_detail["connections"]["inputs"] == []
    arch_readers = {item["title"] for item in arch_detail["connections"]["outputs"]}
    assert "Engineering Planning" in arch_readers

    # Attempting to add a writer to a guidance context via PUT /v1/contexts/{id}/connections -> 400
    bad_put = client.put(
        f"/v1/contexts/{arch_id}/connections",
        headers=headers,
        json={"input_agent_ids": [comp_id], "output_agent_ids": []},
    )
    assert bad_put.status_code == 400

    # Adding Competitive Researcher as a downstream reader on Account & Prospect Conversations mints a new agent_version on Competitive Researcher
    comp_before = client.get(f"/v1/agents/{comp_id}", headers=headers).json()["configure"]["version_num"]
    existing_writer_ids = [item["node_id"] for item in calls_detail["connections"]["inputs"]]
    existing_reader_ids = [item["node_id"] for item in calls_detail["connections"]["outputs"]]

    rewire_resp = client.put(
        f"/v1/contexts/{calls_id}/connections",
        headers=headers,
        json={
            "input_agent_ids": existing_writer_ids,
            "output_agent_ids": existing_reader_ids + [comp_id],
        },
    )
    assert rewire_resp.status_code == 200, rewire_resp.text
    assert any(item["node_id"] == comp_id for item in rewire_resp.json()["outputs"])

    comp_after = client.get(f"/v1/agents/{comp_id}", headers=headers).json()["configure"]["version_num"]
    assert comp_after == comp_before + 1

    # Restore original readers on Account & Prospect Conversations
    restore_resp = client.put(
        f"/v1/contexts/{calls_id}/connections",
        headers=headers,
        json={
            "input_agent_ids": existing_writer_ids,
            "output_agent_ids": existing_reader_ids,
        },
    )
    assert restore_resp.status_code == 200


def test_context_versions_revert_and_collection_children_modes() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'sales/pricing-packaging'",
                (tenant_id,),
            )
            guidance_id = str(cur.fetchone()["id"])
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'raw/prospect-calls'",
                (tenant_id,),
            )
            append_col_id = str(cur.fetchone()["id"])
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'product/prds'",
                (tenant_id,),
            )
            keyed_col_id = str(cur.fetchone()["id"])
            cur.execute(
                "delete from contexts where tenant_id = %s and path in ('raw/prospect-calls/call-immutable-test', 'product/prds/prd-enterprise-rbac')",
                (tenant_id,),
            )

    # 1) Guidance context: human commit + version inspection + revert
    g_detail = client.get(f"/v1/contexts/{guidance_id}", headers=headers).json()
    v1_id = g_detail["configure"]["current_version_id"]
    v1_md = g_detail["configure"]["markdown"]

    v2_resp = client.post(
        f"/v1/contexts/{guidance_id}/versions",
        headers=headers,
        json={
            "properties": {"tier": "enterprise", "updated_by": "pm"},
            "markdown": "# Pricing & Packaging\n\nEnterprise tier starts at $48k ARR.",
            "change_summary": "Added enterprise floor",
        },
    )
    assert v2_resp.status_code == 201, v2_resp.text
    v2_id = v2_resp.json()["context_version_id"]

    v2_snap = client.get(f"/v1/contexts/{guidance_id}/versions/{v2_id}", headers=headers).json()
    assert v2_snap["properties"]["tier"] == "enterprise"
    assert "$48k ARR" in v2_snap["markdown"]

    # Non-human actor rejected on guidance context
    bad_actor = client.post(
        f"/v1/contexts/{guidance_id}/versions",
        headers=headers,
        json={
            "actor_type": "agent",
            "properties": {"tier": "illegal"},
            "markdown": "# Illegal Agent Edit",
            "change_summary": "Should fail",
        },
    )
    assert bad_actor.status_code == 400

    # Revert guidance context back to v1
    rev_resp = client.post(
        f"/v1/contexts/{guidance_id}/versions/{v1_id}/revert",
        headers=headers,
    )
    assert rev_resp.status_code == 201, rev_resp.text
    assert rev_resp.json()["reverted_to_version_id"] == v1_id
    g_reverted = client.get(f"/v1/contexts/{guidance_id}", headers=headers).json()
    assert g_reverted["configure"]["markdown"] == v1_md

    # 2) append_only collection child: create v1 succeeds, mutating after v1 returns 409 Conflict
    append_child_resp = client.post(
        f"/v1/contexts/{append_col_id}/children",
        headers=headers,
        json={
            "key": "call-immutable-test",
            "title": "Immutable Call Transcript",
            "properties": {"speaker": "AE", "duration_sec": 420},
            "markdown": "# Call Transcript\n\nCustomer asked about SOC 2.",
            "change_summary": "Appended call transcript",
        },
    )
    assert append_child_resp.status_code == 201, append_child_resp.text
    append_child_id = append_child_resp.json()["id"]

    # Mutating an append_only child via POST /versions, PATCH, or duplicate key POST /children returns 409
    assert (
        client.post(
            f"/v1/contexts/{append_child_id}/versions",
            headers=headers,
            json={"properties": {"speaker": "AE"}, "markdown": "# Mutated"},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/v1/contexts/{append_child_id}",
            headers=headers,
            json={"markdown": "# Mutated via PATCH"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/v1/contexts/{append_col_id}/children",
            headers=headers,
            json={
                "key": "call-immutable-test",
                "title": "Overwrite attempt",
                "markdown": "# Overwrite",
            },
        ).status_code
        == 409
    )

    # 3) keyed collection child: create v1 on first call, upsert v2 on second call with same key, and revert to v1
    keyed_v1_resp = client.post(
        f"/v1/contexts/{keyed_col_id}/children",
        headers=headers,
        json={
            "key": "prd-enterprise-rbac",
            "title": "Enterprise Swimlane & Node RBAC",
            "properties": {"status": "draft", "priority": "P0"},
            "markdown": "# Enterprise Swimlane & Node RBAC\n\nDraft v1.",
            "change_summary": "Created initial PRD draft",
        },
    )
    assert keyed_v1_resp.status_code == 201, keyed_v1_resp.text
    prd_child = keyed_v1_resp.json()
    prd_child_id = prd_child["id"]
    prd_v1_id = prd_child["configure"]["current_version_id"]
    assert prd_child["configure"]["version_num"] == 1

    keyed_v2_resp = client.post(
        f"/v1/contexts/{keyed_col_id}/children",
        headers=headers,
        json={
            "key": "prd-enterprise-rbac",
            "title": "Enterprise Swimlane & Node RBAC",
            "properties": {"status": "approved", "priority": "P0"},
            "markdown": "# Enterprise Swimlane & Node RBAC\n\nApproved v2 spec.",
            "change_summary": "Approved PRD",
        },
    )
    assert keyed_v2_resp.status_code == 201, keyed_v2_resp.text
    prd_v2 = keyed_v2_resp.json()
    assert prd_v2["id"] == prd_child_id
    assert prd_v2["configure"]["version_num"] == 2
    assert prd_v2["configure"]["properties"]["status"] == "approved"

    # Revert keyed child back to v1 and verify properties + markdown restore
    prd_revert = client.post(
        f"/v1/contexts/{prd_child_id}/versions/{prd_v1_id}/revert",
        headers=headers,
    )
    assert prd_revert.status_code == 201, prd_revert.text
    prd_after_revert = client.get(f"/v1/contexts/{prd_child_id}", headers=headers).json()
    assert prd_after_revert["configure"]["version_num"] == 3
    assert prd_after_revert["configure"]["properties"]["status"] == "draft"
    assert "Draft v1." in prd_after_revert["configure"]["markdown"]


def test_templates_filter_agent_context_and_directional_connector() -> None:
    seed_dogfood()
    client = TestClient(create_app())
    headers = _admin_headers()

    for context_kind in ("guidance", "document", "collection"):
        ctx_tpl_resp = client.get(
            "/v1/templates",
            params={"target_type": "context", "context_node_kind": context_kind},
            headers=headers,
        )
        assert ctx_tpl_resp.status_code == 200, ctx_tpl_resp.text
        ctx_templates = ctx_tpl_resp.json()["templates"]
        assert ctx_templates, context_kind
        for template in ctx_templates:
            assert template.get("executor_kind") is None
            assert template["context_node_kind"] == context_kind
            assert template["target_type"] == "context"

    specialist_resp = client.get(
        "/v1/templates",
        params={"target_type": "agent", "executor_kind": "specialist"},
        headers=headers,
    )
    assert specialist_resp.status_code == 200, specialist_resp.text
    specialist_templates = specialist_resp.json()["templates"]
    specialist_slugs = {item["slug"] for item in specialist_templates}
    specialist_titles = {item.get("title") or item.get("name") for item in specialist_templates}
    assert {"tavus-inbound-sdr", "tavus-in-app-support"} <= specialist_slugs
    assert "Agent Supervisor" not in specialist_titles
    assert "agent-supervisor" not in specialist_slugs

    gong_pull_resp = client.get(
        "/v1/templates",
        params={
            "target_type": "agent",
            "target_connector_type": "gong",
            "direction": "pull",
        },
        headers=headers,
    )
    assert gong_pull_resp.status_code == 200, gong_pull_resp.text
    gong_pull_templates = gong_pull_resp.json()["templates"]
    assert gong_pull_templates
    gong_pull = next(
        item
        for item in gong_pull_templates
        if item.get("executor_kind") == "python_connector"
    )
    assert gong_pull["recommended_output_paths"]

    jira_push_resp = client.get(
        "/v1/templates",
        params={
            "target_type": "agent",
            "target_connector_type": "jira",
            "direction": "push",
        },
        headers=headers,
    )
    assert jira_push_resp.status_code == 200, jira_push_resp.text
    jira_push_templates = jira_push_resp.json()["templates"]
    assert jira_push_templates
    jira_push = next(item for item in jira_push_templates if item.get("executor_kind") == "llm")
    assert jira_push["recommended_input_paths"]


def test_unbound_connector_forced_off_and_blocks_enable() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "delete from agents where tenant_id = %s and slug = %s",
                (tenant_id, "test-unbound-jira-connector"),
            )
            cur.execute(
                "delete from connector_connections where tenant_id = %s and name = %s",
                (tenant_id, "Test Jira Bind Secret"),
            )

    create_resp = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "name": "Test Unbound Jira Connector",
            "slug": "test-unbound-jira-connector",
            "description": "Wizard guardrail: unbound connector must stay off",
            "department": "engineering",
            "executor_kind": "python_connector",
            "connector_type": "jira",
            "is_enabled": True,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    agent_id = created["id"]
    assert created["is_enabled"] is False
    assert created["configure"]["connector_type"] == "jira"

    enable_blocked = client.patch(
        f"/v1/agents/{agent_id}",
        headers=headers,
        json={"is_enabled": True},
    )
    assert enable_blocked.status_code == 400

    secret_resp = client.post(
        "/v1/secrets",
        headers=headers,
        json={
            "name": "Test Jira Bind Secret",
            "connector_type": "jira",
            "secret_value": "jira_live_token_ab12",
            "metadata": {"site": "acme.atlassian.net"},
        },
    )
    assert secret_resp.status_code == 201, secret_resp.text
    secret_id = secret_resp.json()["id"]

    detail = client.get(f"/v1/agents/{agent_id}", headers=headers).json()
    cfg = detail["configure"]
    bind_resp = client.post(
        f"/v1/agents/{agent_id}/versions",
        headers=headers,
        json={
            "connection_id": secret_id,
            "handler_ref": cfg["handler_ref"],
            "config": cfg.get("config", {}),
            "template_ref": cfg.get("template_ref"),
        },
    )
    assert bind_resp.status_code == 201, bind_resp.text

    enable_ok = client.patch(
        f"/v1/agents/{agent_id}",
        headers=headers,
        json={"is_enabled": True},
    )
    assert enable_ok.status_code == 200, enable_ok.text
    assert enable_ok.json()["is_enabled"] is True

    client.delete(f"/v1/agents/{agent_id}", headers=headers)
    client.delete(f"/v1/secrets/{secret_id}", headers=headers)


def test_auto_slug_and_path_disambiguation() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    agent_slugs: list[str] = []
    agent_ids: list[str] = []
    ctx_paths: list[str] = []
    ctx_ids: list[str] = []

    for _ in range(2):
        agent_resp = client.post(
            "/v1/agents",
            headers=headers,
            json={
                "name": "Auto Slug Collision Agent",
                "description": "Hidden slug disambiguation",
                "department": "engineering",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "prompt": "Test slug auto-derivation.",
            },
        )
        assert agent_resp.status_code == 201, agent_resp.text
        payload = agent_resp.json()
        agent_ids.append(payload["id"])
        agent_slugs.append(payload["slug"])

    assert len(set(agent_slugs)) == 2

    for _ in range(2):
        ctx_resp = client.post(
            "/v1/contexts",
            headers=headers,
            json={
                "title": "Auto Path Collision Context",
                "description": "Hidden path disambiguation",
                "department": "engineering",
                "node_kind": "document",
                "markdown": "# Collision path test",
            },
        )
        assert ctx_resp.status_code == 201, ctx_resp.text
        payload = ctx_resp.json()
        ctx_ids.append(payload["id"])
        ctx_paths.append(payload["path"])

    assert len(set(ctx_paths)) == 2

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            for agent_id in agent_ids:
                cur.execute(
                    "delete from agents where tenant_id = %s and id = %s",
                    (tenant_id, UUID(agent_id)),
                )
            for ctx_id in ctx_ids:
                cur.execute(
                    "delete from contexts where tenant_id = %s and id = %s",
                    (tenant_id, UUID(ctx_id)),
                )


def test_create_tavus_specialist_and_context_from_template() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "delete from agents where tenant_id = %s and slug = %s",
                (tenant_id, "test-tavus-specialist-wizard"),
            )
            cur.execute(
                "delete from contexts where tenant_id = %s and path like %s",
                (tenant_id, "sales/test-tavus-ctx-%"),
            )

    tavus_resp = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "name": "Test Tavus Specialist Wizard",
            "slug": "test-tavus-specialist-wizard",
            "description": "Created from Tavus wizard preset",
            "department": "sales",
            "executor_kind": "specialist",
            "template_ref": "tavus-inbound-sdr",
        },
    )
    assert tavus_resp.status_code == 201, tavus_resp.text
    tavus_created = tavus_resp.json()
    tavus_id = tavus_created["id"]
    tavus_detail = client.get(f"/v1/agents/{tavus_id}", headers=headers).json()
    tavus_cfg = tavus_detail["configure"]
    handler_ref = tavus_detail.get("handler_ref") or tavus_cfg.get("handler_ref")
    assert handler_ref == "specialist.tavus_sdr"
    assert (
        "tavus" in tavus_cfg.get("config", {})
        or tavus_cfg.get("surface")
        or "tavus" in str(tavus_cfg).lower()
    )

    ctx_resp = client.post(
        "/v1/contexts",
        headers=headers,
        json={
            "title": "Test Transcript Collection From Template",
            "description": "Context template defaulting",
            "department": "sales",
            "template_ref": "ctx-collection-transcripts",
        },
    )
    assert ctx_resp.status_code == 201, ctx_resp.text
    ctx_created = ctx_resp.json()
    ctx_id = ctx_created["id"]
    assert ctx_created["node_kind"] == "collection"
    assert ctx_created["collection_mode"] == "append_only"

    client.delete(f"/v1/contexts/{ctx_id}", headers=headers)
    client.delete(f"/v1/agents/{tavus_id}", headers=headers)


def test_create_two_node_connector_and_paired_agent() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "delete from agents where tenant_id = %s and slug in (%s, %s)",
                (
                    tenant_id,
                    "test-paired-jira-connector",
                    "test-paired-jira-push-agent",
                ),
            )
            cur.execute(
                "select id from contexts where tenant_id = %s and path = 'engineering/stories'",
                (tenant_id,),
            )
            stories_id = str(cur.fetchone()["id"])

    connector_resp = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "name": "Test Paired Jira Connector",
            "slug": "test-paired-jira-connector",
            "description": "MCP connector half of a push pair",
            "department": "engineering",
            "executor_kind": "python_connector",
            "connector_type": "jira",
        },
    )
    assert connector_resp.status_code == 201, connector_resp.text
    connector = connector_resp.json()
    connector_id = connector["id"]
    assert connector["is_enabled"] is False

    paired_resp = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "name": "Test Paired Jira Push Agent",
            "slug": "test-paired-jira-push-agent",
            "description": "Push agent wired to connector",
            "department": "engineering",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "prompt": "Transform Stories into Jira updates.",
            "inputs": [
                {
                    "source_context_id": stories_id,
                    "slot_name": "stories",
                    "read_mode": "full_doc",
                    "triggers_run": True,
                }
            ],
            "outputs": [{"target_agent_id": connector_id, "slot_name": "jira_connector"}],
        },
    )
    assert paired_resp.status_code == 201, paired_resp.text
    paired = paired_resp.json()
    paired_id = paired["id"]

    graph_resp = client.get("/v1/graph", headers=headers)
    assert graph_resp.status_code == 200
    graph_edges = {
        (edge["source"], edge["target"]) for edge in graph_resp.json()["edges"]
    }
    assert (paired_id, connector_id) in graph_edges

    paired_connections = client.get(
        f"/v1/agents/{paired_id}/connections",
        headers=headers,
    ).json()
    output_targets = {
        item.get("node_id") or item.get("target_agent_id")
        for item in paired_connections["outputs"]
    }
    assert connector_id in output_targets

    paired_version_before = client.get(f"/v1/agents/{paired_id}", headers=headers).json()[
        "configure"
    ]["version_num"]

    del_connector = client.delete(f"/v1/agents/{connector_id}", headers=headers)
    assert del_connector.status_code == 200, del_connector.text

    paired_after = client.get(f"/v1/agents/{paired_id}", headers=headers).json()
    assert paired_after["configure"]["version_num"] == paired_version_before + 1
    assert paired_after["connections"]["outputs"] == []

    graph_after = client.get("/v1/graph", headers=headers).json()
    assert not any(
        edge["source"] == paired_id and edge["target"] == connector_id
        for edge in graph_after["edges"]
    )

    client.delete(f"/v1/agents/{paired_id}", headers=headers)


def test_manual_agent_run_endpoint() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = {"X-Tenant-Slug": "dogfood"}
    run_id: str | None = None
    try:
        models_resp = client.get("/v1/models", headers=headers)
        assert models_resp.status_code == 200, models_resp.text
        model_ids = {m["id"] for m in models_resp.json()["models"]}
        assert "gpt-5.4" not in model_ids
        for expected_id in (
            "claude-sonnet-4-6",
            "claude-opus-4-6",
            "gemini-2.5-pro",
            "gemini-2.5-flash",
        ):
            assert expected_id in model_ids

        graph_resp = client.get("/v1/graph", headers=headers)
        assert graph_resp.status_code == 200, graph_resp.text
        nodes = graph_resp.json()["nodes"]
        llm_agent = next(
            n
            for n in nodes
            if n.get("kind") == "agent-llm"
            and n.get("slug") == "product-researcher"
        )
        agent_id = llm_agent["id"]
        was_enabled = bool(llm_agent.get("is_enabled"))
        if not was_enabled:
            enable_resp = client.patch(
                f"/v1/agents/{agent_id}",
                headers=headers,
                json={"is_enabled": True},
            )
            assert enable_resp.status_code == 200, enable_resp.text

        first_run = client.post(f"/v1/agents/{agent_id}/run", headers=headers)
        assert first_run.status_code == 202, first_run.text
        first_body = first_run.json()
        run_id = first_body["run_id"]
        assert first_body["agent_id"] == str(agent_id)
        assert first_body["status"] == "pending"
        assert first_body["trigger_reason"] == "manual"

        second_run = client.post(f"/v1/agents/{agent_id}/run", headers=headers)
        assert second_run.status_code == 202, second_run.text
        assert second_run.json()["run_id"] == run_id

        stop_resp = client.post(f"/v1/agents/{agent_id}/stop", headers=headers)
        assert stop_resp.status_code == 200, stop_resp.text
        stop_body = stop_resp.json()
        assert stop_body["agent_id"] == str(agent_id)
        assert stop_body["stopped_count"] >= 1
        assert run_id in stop_body["stopped_run_ids"]

        detail_after_stop = client.get(f"/v1/agents/{agent_id}", headers=headers).json()
        stopped_row = next(r for r in detail_after_stop["status"]["runs"] if r["id"] == run_id)
        assert stopped_row["status"] == "skipped_noop"
        assert stopped_row["status_message"] == "Stopped by user"

        # Queue another run and verify disabling the agent auto-cancels it
        third_run = client.post(f"/v1/agents/{agent_id}/run", headers=headers)
        assert third_run.status_code == 202, third_run.text
        third_run_id = third_run.json()["run_id"]

        disable_resp = client.patch(
            f"/v1/agents/{agent_id}",
            headers=headers,
            json={"is_enabled": False},
        )
        assert disable_resp.status_code == 200, disable_resp.text
        disabled_row = next(
            r for r in disable_resp.json()["status"]["runs"] if r["id"] == third_run_id
        )
        assert disabled_row["status"] == "skipped_noop"
        assert disabled_row["status_message"] == "Stopped (node disabled)"

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute("delete from agent_runs where id = %s", (UUID(third_run_id),))

        if was_enabled:
            client.patch(
                f"/v1/agents/{agent_id}",
                headers=headers,
                json={"is_enabled": True},
            )

        comp_agent = next(n for n in nodes if n.get("slug") == "competitive-researcher")
        view_forbidden = client.post(
            f"/v1/agents/{comp_agent['id']}/run",
            headers=_group_headers("sales"),
        )
        assert view_forbidden.status_code == 403
        stop_forbidden = client.post(
            f"/v1/agents/{comp_agent['id']}/stop",
            headers=_group_headers("sales"),
        )
        assert stop_forbidden.status_code == 403

        specialist = next(n for n in nodes if n.get("slug") == "inbound-sdr")
        specialist_bad = client.post(
            f"/v1/agents/{specialist['id']}/run",
            headers=headers,
        )
        assert specialist_bad.status_code == 400
    finally:
        if run_id is not None:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from agent_runs where id = %s", (UUID(run_id),))

