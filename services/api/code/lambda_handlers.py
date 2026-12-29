"""AWS Lambda entrypoints for API, worker, dispatcher, and migrate."""

from __future__ import annotations

import logging
import os
from typing import Any

from aiorg.aws_runtime import dispatch_due_work, handle_sqs_message, run_forward_migrations

logger = logging.getLogger(__name__)

_mangum_handler: Any | None = None


def assert_prod_runtime_config() -> None:
    app_env = os.environ.get("APP_ENV", "local").strip().lower()
    if app_env not in {"prod", "production"}:
        return

    if os.environ.get("AUTH_MODE", "").strip().lower() == "dev_bypass":
        raise RuntimeError("AUTH_MODE=dev_bypass is forbidden in production")

    if os.environ.get("BACKOFFICE_AUTH_MODE", "").strip().lower() == "dev_bypass":
        raise RuntimeError("BACKOFFICE_AUTH_MODE=dev_bypass is forbidden in production")

    if os.environ.get("SECRET_BACKEND", "local_vault").strip().lower() == "local_vault":
        raise RuntimeError("SECRET_BACKEND=local_vault is forbidden in production")

    if os.environ.get("ALLOW_UNSIGNED_WEBHOOKS", "0").strip() == "1":
        raise RuntimeError("ALLOW_UNSIGNED_WEBHOOKS=1 is forbidden in production")

    if os.environ.get("LLM_BACKEND", "").strip().lower() != "bedrock":
        raise RuntimeError("LLM_BACKEND must be bedrock in production")

    if os.environ.get("APPSYNC_EVENTS_HTTP_DOMAIN", "").strip():
        if not os.environ.get("CHAT_EVENTS_SIGNING_SECRET", "").strip():
            raise RuntimeError(
                "CHAT_EVENTS_SIGNING_SECRET is required in production when "
                "APPSYNC_EVENTS_HTTP_DOMAIN is set"
            )


def _load_secrets_safe() -> None:
    try:
        from aiorg.platform_secrets import load_platform_secrets_from_aws

        load_platform_secrets_from_aws()
    except Exception:
        logger.debug("platform secrets preload skipped", exc_info=True)


def _get_mangum():
    global _mangum_handler
    if _mangum_handler is None:
        from mangum import Mangum

        from app import app

        _mangum_handler = Mangum(app, lifespan="off")
    return _mangum_handler


def appsync_authorizer_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    _load_secrets_safe()
    assert_prod_runtime_config()
    token = str(event.get("authorizationToken") or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    req_ctx = event.get("requestContext") or {}
    operation = str(req_ctx.get("operation") or "").strip().upper()
    channel = str(req_ctx.get("channel") or "").strip()

    try:
        from aiorg.chat import events_bus

        if operation == "EVENT_PUBLISH":
            return {"isAuthorized": False}
        if operation == "EVENT_SUBSCRIBE":
            if not channel:
                return {"isAuthorized": False}
            claims = events_bus.verify_channel_token(token, expected_channel=channel)
        elif operation == "EVENT_CONNECT":
            claims = events_bus.verify_channel_token(token, expected_channel=None)
        else:
            return {"isAuthorized": False}

        if claims is None:
            return {"isAuthorized": False}
        return {
            "isAuthorized": True,
            "handlerContext": {
                "tenant_id": str(claims["tenant_id"]),
                "user_id": str(claims["sub"]),
                "thread_id": str(claims["thread_id"]),
            },
        }
    except Exception:
        logger.warning("appsync_authorizer_handler failed", exc_info=True)
        return {"isAuthorized": False}


def api_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    _load_secrets_safe()
    assert_prod_runtime_config()
    return _get_mangum()(event, context)


def worker_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    _load_secrets_safe()
    assert_prod_runtime_config()
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        try:
            handle_sqs_message(record["body"])
        except Exception:
            logger.exception("sqs record failed: %s", record.get("messageId"))
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}


def dispatcher_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    _load_secrets_safe()
    assert_prod_runtime_config()
    return dispatch_due_work()


def migrate_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    _load_secrets_safe()
    assert_prod_runtime_config()
    result = dict(run_forward_migrations())
    if isinstance(event, dict) and (
        event.get("reestablish_dogfood") or event.get("seed_dogfood")
    ):
        from aiorg import seed

        dogfood_summary = seed.reestablish_dogfood_tenant(
            wipe=bool(event.get("reestablish_dogfood")),
            auth0_org_id=(event.get("dogfood_auth0_org_id") or None),
            admin_email=(event.get("dogfood_admin_email") or None),
            admin_user_id=(event.get("dogfood_admin_user_id") or None),
        )
        result["dogfood"] = dogfood_summary
    return result