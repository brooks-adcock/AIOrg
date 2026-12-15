from __future__ import annotations

from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from aiorg import db
from aiorg.auth import (
    Auth0IdentityProvider,
    DevBypassIdentityProvider,
    assert_auth_config,
    get_identity_provider,
)
from aiorg.llm import (
    BedrockConverseLlmRuntime,
    LocalDeterministicLlmRuntime,
    assert_llm_config,
    get_llm_provider,
    get_llm_runtime,
)
from aiorg.secrets import (
    AwsSecretsManagerVault,
    LocalPostgresSecretVault,
    assert_secret_config,
    get_secret_vault,
)
from aiorg.seed import TENANT_SLUG, seed_dogfood
from app import create_app


def test_create_rotate_and_mask_secret() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())

    admin_headers = {
        "X-Tenant-Slug": TENANT_SLUG,
        "X-Dev-User-Id": "dev-admin",
    }
    raw_secret = "zd_secret_live_token_9f2a"

    # Cleanup any prior test secret row
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "delete from connector_connections where tenant_id = %s and name = %s",
                (tenant_id, "Test Zendesk Prod"),
            )

    create_resp = client.post(
        "/v1/secrets",
        headers=admin_headers,
        json={
            "name": "Test Zendesk Prod",
            "connector_type": "zendesk",
            "secret_value": raw_secret,
            "metadata": {"subdomain": "acme-support"},
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    secret_id = created["id"]
    assert created["name"] == "Test Zendesk Prod"
    assert created["connector_type"] == "zendesk"
    assert created["masked_hint"] == "••••9f2a"
    assert created["metadata"] == {"subdomain": "acme-support"}
    assert "secret_value" not in created
    assert "secret_ref" not in created
    assert raw_secret not in create_resp.text

    # Verify DB does not store plaintext in connector_connections or secret_vault_entries
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select secret_ref, masked_hint, metadata::text as meta_text from connector_connections where id = %s",
                (UUID(secret_id),),
            )
            conn_row = cur.fetchone()
            assert conn_row is not None
            assert conn_row["secret_ref"].startswith("vault:")
            assert raw_secret not in conn_row["secret_ref"]
            assert raw_secret not in conn_row["masked_hint"]
            assert raw_secret not in conn_row["meta_text"]

            cur.execute(
                "select ciphertext_b64 from secret_vault_entries where tenant_id = %s and secret_ref = %s",
                (tenant_id, conn_row["secret_ref"]),
            )
            vault_row = cur.fetchone()
            assert vault_row is not None
            assert raw_secret not in vault_row["ciphertext_b64"]

    # GET /v1/secrets as security-it (can_manage_secrets=True) returns full metadata
    sec_headers = {
        "X-Tenant-Slug": TENANT_SLUG,
        "X-Dev-User-Id": "sec-user",
        "X-Dev-Group-Slug": "security-it",
    }
    full_list_resp = client.get(
        "/v1/secrets",
        params={"connector_type": "zendesk"},
        headers=sec_headers,
    )
    assert full_list_resp.status_code == 200
    full_items = full_list_resp.json()["secrets"]
    matching = next(item for item in full_items if item["id"] == secret_id)
    assert matching["masked_hint"] == "••••9f2a"
    assert matching["metadata"] == {"subdomain": "acme-support"}
    assert "used_by" in matching

    # GET /v1/secrets as standard sales user (can_manage_secrets=False) returns minimal selector projection
    sales_headers = {
        "X-Tenant-Slug": TENANT_SLUG,
        "X-Dev-User-Id": "sales-rep",
        "X-Dev-Group-Slug": "sales",
    }
    min_list_resp = client.get(
        "/v1/secrets",
        params={"connector_type": "zendesk"},
        headers=sales_headers,
    )
    assert min_list_resp.status_code == 200
    min_items = min_list_resp.json()["secrets"]
    min_matching = next(item for item in min_items if item["id"] == secret_id)
    assert set(min_matching.keys()) == {"id", "name", "connector_type"}
    assert "masked_hint" not in min_matching
    assert "metadata" not in min_matching
    assert "used_by" not in min_matching

    # Standard user cannot create, rotate, or delete secrets (403 Forbidden)
    assert (
        client.post(
            "/v1/secrets",
            headers=sales_headers,
            json={"name": "Forbidden Secret", "connector_type": "zendesk", "secret_value": "abcd1234"},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/v1/secrets/{secret_id}",
            headers=sales_headers,
            json={"secret_value": "rotated_token_7788"},
        ).status_code
        == 403
    )
    assert client.delete(f"/v1/secrets/{secret_id}", headers=sales_headers).status_code == 403

    # Rotate secret in place as security-it user without changing id
    rotated_secret = "zd_secret_rotated_token_7788"
    rotate_resp = client.patch(
        f"/v1/secrets/{secret_id}",
        headers=sec_headers,
        json={"secret_value": rotated_secret, "metadata": {"subdomain": "acme-v2"}},
    )
    assert rotate_resp.status_code == 200, rotate_resp.text
    rotated = rotate_resp.json()
    assert rotated["id"] == secret_id
    assert rotated["masked_hint"] == "••••7788"
    assert rotated["metadata"] == {"subdomain": "acme-v2"}
    assert rotated_secret not in rotate_resp.text

    # Delete unbound secret succeeds
    del_resp = client.delete(f"/v1/secrets/{secret_id}", headers=sec_headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted_id"] == secret_id


def test_delete_secret_in_use_blocked() -> None:
    seed_dogfood()
    client = TestClient(create_app())
    headers = {"X-Tenant-Slug": TENANT_SLUG, "X-Dev-User-Id": "dev-admin"}

    list_resp = client.get("/v1/secrets", params={"connector_type": "salesforce"}, headers=headers)
    assert list_resp.status_code == 200
    sf_secret = next(
        item for item in list_resp.json()["secrets"] if item["name"] == "salesforce-platform"
    )
    used_slugs = {u["slug"] for u in sf_secret["used_by"]}
    assert "salesforce" in used_slugs or "salesforce-pull" in used_slugs

    del_resp = client.delete(f"/v1/secrets/{sf_secret['id']}", headers=headers)
    assert del_resp.status_code == 409


def test_prod_mode_rejects_local_adapters_and_resolves_aws_seams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])

    # 1. Fail-closed checks when APP_ENV=prod is paired with any dev adapter
    monkeypatch.setenv("APP_ENV", "prod")

    monkeypatch.setenv("AUTH_MODE", "dev_bypass")
    with pytest.raises(RuntimeError, match="AUTH_MODE=dev_bypass is forbidden"):
        assert_auth_config()
    with pytest.raises(RuntimeError, match="AUTH_MODE=dev_bypass is forbidden"):
        get_identity_provider()

    monkeypatch.setenv("SECRET_BACKEND", "local_vault")
    with pytest.raises(RuntimeError, match="SECRET_BACKEND=local_vault is forbidden"):
        assert_secret_config()
    with pytest.raises(RuntimeError, match="SECRET_BACKEND=local_vault is forbidden"):
        get_secret_vault()
    with pytest.raises(RuntimeError, match="SECRET_BACKEND=local_vault is forbidden"):
        LocalPostgresSecretVault()

    monkeypatch.setenv("LLM_BACKEND", "local_deterministic")
    with pytest.raises(RuntimeError, match="LLM_BACKEND=local_deterministic is forbidden"):
        assert_llm_config()
    with pytest.raises(RuntimeError, match="LLM_BACKEND=local_deterministic is forbidden"):
        get_llm_runtime()
    with pytest.raises(RuntimeError, match="LLM_BACKEND=local_deterministic is forbidden"):
        get_llm_provider()

    monkeypatch.setenv("LLM_BACKEND", "direct")
    with pytest.raises(RuntimeError, match="LLM_BACKEND=direct is forbidden"):
        assert_llm_config()
    with pytest.raises(RuntimeError, match="LLM_BACKEND=direct is forbidden"):
        get_llm_runtime()
    with pytest.raises(RuntimeError, match="LLM_BACKEND=direct is forbidden"):
        get_llm_provider()

    # 2. Verify prod adapters resolve cleanly when configured for prod
    monkeypatch.setenv("AUTH_MODE", "auth0")
    assert isinstance(get_identity_provider(), Auth0IdentityProvider)

    # 3. Verify AwsSecretsManagerVault via mocked boto3 client
    calls: list[tuple[str, dict]] = []

    class FakeSecretsManagerClient:
        def create_secret(self, **kwargs):
            calls.append(("create_secret", kwargs))
            return {"ARN": "arn:aws:secretsmanager:us-east-1:123456789012:secret:aiorg/prod/test"}

        def put_secret_value(self, **kwargs):
            calls.append(("put_secret_value", kwargs))
            return {"ARN": kwargs["SecretId"]}

        def delete_secret(self, **kwargs):
            calls.append(("delete_secret", kwargs))
            return {"ARN": kwargs["SecretId"]}

    aws_vault = AwsSecretsManagerVault(client=FakeSecretsManagerClient(), prefix="aiorg/prod")
    arn, hint = aws_vault.store_secret(
        None,
        tenant_id=tenant_id,
        name="prod-sf",
        connector_type="salesforce",
        secret_value="sfdc_live_token_1234",
    )
    assert arn.startswith("arn:aws:secretsmanager:")
    assert hint == "••••1234"
    new_hint = aws_vault.rotate_secret(
        None,
        tenant_id=tenant_id,
        secret_ref=arn,
        secret_value="sfdc_live_token_5678",
    )
    assert new_hint == "••••5678"
    aws_vault.delete_secret(None, tenant_id=tenant_id, secret_ref=arn)
    assert [c[0] for c in calls] == ["create_secret", "put_secret_value", "delete_secret"]

    # 4. Verify BedrockConverseLlmRuntime via mocked boto3 bedrock-runtime client
    class FakeBedrockClient:
        def converse(self, **kwargs):
            assert kwargs["modelId"] == "us.anthropic.claude-sonnet-4-6"
            return {
                "output": {
                    "message": {
                        "content": [
                            {"text": "Updated prompt from Bedrock with unit-test verification gate."}
                        ]
                    }
                }
            }

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    bedrock_runtime = BedrockConverseLlmRuntime(client=FakeBedrockClient())
    draft = bedrock_runtime.coedit_agent(
        agent_name="Engineering Manager",
        current_prompt="Initial prompt",
        current_model="claude-sonnet-4-6",
        current_allow_internet_access=False,
        instruction="Require unit test verification and live web search.",
    )
    assert draft["prompt"] == "Updated prompt from Bedrock with unit-test verification gate."
    assert draft["allow_internet_access"] is True
    assert "langfuse_trace_id" in draft

    # Restore local env and verify local adapters resolve
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("AUTH_MODE", "dev_bypass")
    monkeypatch.setenv("SECRET_BACKEND", "local_vault")
    monkeypatch.setenv("LLM_BACKEND", "local_deterministic")
    assert isinstance(get_identity_provider(), DevBypassIdentityProvider)
    assert isinstance(get_secret_vault(), LocalPostgresSecretVault)
    assert isinstance(get_llm_runtime(), LocalDeterministicLlmRuntime)
