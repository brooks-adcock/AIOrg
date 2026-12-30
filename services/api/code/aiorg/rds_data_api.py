"""AWS RDS Data API adapter matching the psycopg connection/cursor surface."""

from __future__ import annotations

import functools
import json
import os
import re
import time
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from botocore.exceptions import ClientError
from psycopg.types.json import Jsonb

_ANY_PARAM_RE = re.compile(r"\bany\s*\(\s*:(\w+)\s*\)", re.IGNORECASE)
_NAMED_PARAM_RE = re.compile(r"%\((\w+)\)s")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHORT_TZ_OFFSET_RE = re.compile(r"([+-]\d{2})$")
_FRAC_SECONDS_RE = re.compile(r"\.(\d+)")

_TRANSIENT_RDS_ERROR_CODES = frozenset(
    {
        "DatabaseResumingException",
        "HttpEndpointNotEnabledException",
        "ThrottlingException",
        "ServiceUnavailableException",
        "InternalServerError",
    }
)


def _is_transient_rds_data_api_error(exc: BaseException) -> bool:
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if code in _TRANSIENT_RDS_ERROR_CODES:
            return True
    message = str(exc).lower()
    return "resuming" in message or "auto-paused" in message


def _call_rds_data_api_with_retry(
    operation: str,
    call: Callable[[], Any],
    *,
    max_attempts: int = 12,
    base_delay_s: float = 2.0,
    max_delay_s: float = 30.0,
) -> Any:
    attempt = 0
    while True:
        try:
            return call()
        except Exception as exc:
            attempt += 1
            if attempt >= max_attempts or not _is_transient_rds_data_api_error(exc):
                raise
            delay = min(max_delay_s, base_delay_s * (2 ** (attempt - 1)))
            time.sleep(delay)


def use_rds_data_api() -> bool:
    backend = os.environ.get("DB_BACKEND", "").strip().lower()
    if backend == "rds_data_api":
        return True
    cluster = bool(os.environ.get("DB_CLUSTER_ARN", "").strip())
    secret = bool(os.environ.get("DB_SECRET_ARN", "").strip())
    database_url = bool(os.environ.get("DATABASE_URL", "").strip())
    return cluster and secret and not database_url


def _format_timestamp_for_rds(value: datetime) -> str:
    """RDS Data API TIMESTAMP typeHint expects space-separated UTC without offset."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    base = value.strftime("%Y-%m-%d %H:%M:%S")
    if value.microsecond:
        frac = f"{value.microsecond:06d}".rstrip("0")
        return f"{base}.{frac}"
    return base


def _parse_rds_timestamp(raw: str, *, aware_utc: bool) -> datetime:
    normalized = raw.strip()
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    else:
        normalized = _SHORT_TZ_OFFSET_RE.sub(r"\1:00", normalized)
    normalized = _FRAC_SECONDS_RE.sub(
        lambda m: "." + m.group(1)[:6].ljust(6, "0"),
        normalized,
        count=1,
    )
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None and aware_utc:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_scalar_pg_array(value: list[Any] | tuple[Any, ...]) -> bool:
    for item in value:
        if isinstance(item, (dict, list, tuple)):
            return False
    return True


def _pg_array_sql_type(value: list[Any] | tuple[Any, ...]) -> str:
    if not value:
        return "text"
    if all(isinstance(item, UUID) for item in value):
        return "uuid"
    if all(isinstance(item, bool) for item in value):
        return "boolean"
    if all(isinstance(item, int) and not isinstance(item, bool) for item in value):
        return "bigint"
    return "text"


def _pg_array_literal(value: list[Any] | tuple[Any, ...]) -> str:
    if not value:
        return "{}"
    elements: list[str] = []
    for item in value:
        if item is None:
            elements.append("NULL")
        elif isinstance(item, UUID):
            elements.append(str(item))
        elif isinstance(item, bool):
            elements.append("true" if item else "false")
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            elements.append(str(item))
        else:
            s = str(item).replace("\\", "\\\\").replace('"', '\\"')
            elements.append(f'"{s}"')
    return "{" + ",".join(elements) + "}"


def _embed_pg_array_value_casts(
    sql: str,
    value_by_name: dict[str, Any],
    *,
    skip_names: set[str],
) -> str:
    for name, value in value_by_name.items():
        if name in skip_names:
            continue
        if not isinstance(value, (list, tuple)) or not _is_scalar_pg_array(value):
            continue
        pattern = re.compile(rf":{re.escape(name)}\b(?!\s*::)")
        if not value:
            # Untyped '{}' resolves to the target column's array type (uuid[], text[], etc.).
            sql = pattern.sub("'{}'", sql)
            continue
        cast = _pg_array_sql_type(value)
        sql = pattern.sub(f":{name}::{cast}[]", sql)
    return sql


def _embed_pg_array_casts(
    sql: str,
    array_param_names: set[str],
    value_for: Callable[[str], Any],
) -> str:
    for name in array_param_names:
        value = value_for(name)
        if not isinstance(value, (list, tuple)):
            continue
        pattern = re.compile(
            rf"\bany\s*\(\s*:{re.escape(name)}\s*\)",
            re.IGNORECASE,
        )
        if not value:
            sql = pattern.sub("any('{}')", sql)
            continue
        cast = _pg_array_sql_type(value)
        sql = pattern.sub(f"any(CAST(:{name} AS {cast}[]))", sql)
    return sql


def _format_sql_parameter(
    name: str,
    value: Any,
    *,
    use_array: bool = False,
) -> dict[str, Any]:
    param: dict[str, Any] = {"name": name}
    if value is None:
        param["value"] = {"isNull": True}
        return param
    if isinstance(value, (list, tuple)):
        if use_array or _is_scalar_pg_array(value):
            # Aurora PostgreSQL Data API rejects arrayValue; use array literal strings.
            param["value"] = {"stringValue": _pg_array_literal(value)}
            return param
    if isinstance(value, bool):
        param["value"] = {"booleanValue": value}
        return param
    if isinstance(value, int) and not isinstance(value, bool):
        param["value"] = {"longValue": value}
        return param
    if isinstance(value, float):
        param["value"] = {"doubleValue": value}
        return param
    if isinstance(value, Decimal):
        param["value"] = {"stringValue": str(value)}
        param["typeHint"] = "DECIMAL"
        return param
    if isinstance(value, UUID):
        param["value"] = {"stringValue": str(value)}
        param["typeHint"] = "UUID"
        return param
    if isinstance(value, Jsonb):
        obj = value.obj if hasattr(value, "obj") else value
        param["value"] = {"stringValue": json.dumps(obj, default=str)}
        param["typeHint"] = "JSON"
        return param
    if isinstance(value, dict):
        param["value"] = {"stringValue": json.dumps(value, default=str)}
        param["typeHint"] = "JSON"
        return param
    if isinstance(value, datetime):
        param["value"] = {"stringValue": _format_timestamp_for_rds(value)}
        param["typeHint"] = "TIMESTAMP"
        return param
    if isinstance(value, date):
        param["value"] = {"stringValue": value.isoformat()}
        param["typeHint"] = "DATE"
        return param
    if isinstance(value, str) and _ISO_DATE_RE.match(value):
        param["value"] = {"stringValue": value}
        param["typeHint"] = "DATE"
        return param
    param["value"] = {"stringValue": str(value)}
    return param


def _translate_named_sql_and_params(
    sql: str,
    params: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]]:
    parts: list[str] = []
    ordered_names: list[str] = []
    seen_names: set[str] = set()
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "%" and i + 1 < len(sql):
            nxt = sql[i + 1]
            if nxt == "%":
                parts.append("%")
                i += 2
                continue
            named = _NAMED_PARAM_RE.match(sql, i)
            if named:
                name = named.group(1)
                parts.append(f":{name}")
                if name not in seen_names:
                    seen_names.add(name)
                    ordered_names.append(name)
                i = named.end()
                continue
        parts.append(ch)
        i += 1
    translated = "".join(parts)

    array_params = {match.group(1) for match in _ANY_PARAM_RE.finditer(translated)}
    translated = _embed_pg_array_casts(translated, array_params, lambda n: params[n])
    translated = _embed_pg_array_value_casts(translated, params, skip_names=array_params)
    parameters: list[dict[str, Any]] = []
    for name in ordered_names:
        if name not in params:
            raise KeyError(name)
        if not re.search(rf":{re.escape(name)}\b", translated):
            continue
        value = params[name]
        parameters.append(
            _format_sql_parameter(
                name,
                value,
                use_array=name in array_params and isinstance(value, (list, tuple)),
            )
        )
    return translated, parameters


def translate_sql_and_params(
    sql: str,
    params: tuple[Any, ...] | list[Any] | dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    if isinstance(params, dict):
        return _translate_named_sql_and_params(sql, params)
    values = list(params or [])
    parts: list[str] = []
    i = 0
    param_count = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "%" and i + 1 < len(sql):
            nxt = sql[i + 1]
            if nxt == "%":
                parts.append("%")
                i += 2
                continue
            if nxt == "s":
                parts.append(f":p{param_count}")
                param_count += 1
                i += 2
                continue
        parts.append(ch)
        i += 1
    translated = "".join(parts)

    array_params = {match.group(1) for match in _ANY_PARAM_RE.finditer(translated)}
    translated = _embed_pg_array_casts(
        translated,
        array_params,
        lambda n: values[int(n[1:])],
    )
    value_by_name = {f"p{idx}": value for idx, value in enumerate(values)}
    translated = _embed_pg_array_value_casts(
        translated, value_by_name, skip_names=array_params
    )
    parameters: list[dict[str, Any]] = []
    for idx, value in enumerate(values):
        name = f"p{idx}"
        if not re.search(rf":{re.escape(name)}\b", translated):
            continue
        parameters.append(
            _format_sql_parameter(
                name,
                value,
                use_array=name in array_params and isinstance(value, (list, tuple)),
            )
        )
    return translated, parameters


def _decode_field(field: dict[str, Any], *, type_name: str | None) -> Any:
    if field.get("isNull"):
        return None
    if "stringValue" in field:
        raw = field["stringValue"]
        if type_name in {"json", "jsonb"}:
            return json.loads(raw)
        if type_name == "uuid":
            return UUID(raw)
        if type_name in {"numeric", "decimal"}:
            return Decimal(raw)
        if type_name in {"timestamptz", "timestamp with time zone"}:
            return _parse_rds_timestamp(raw, aware_utc=True)
        if type_name in {"timestamp", "timestamp without time zone"}:
            return _parse_rds_timestamp(raw, aware_utc=False)
        return raw
    if "longValue" in field:
        if type_name in {"numeric", "decimal"}:
            return Decimal(field["longValue"])
        return field["longValue"]
    if "doubleValue" in field:
        if type_name in {"numeric", "decimal"}:
            return Decimal(str(field["doubleValue"]))
        return field["doubleValue"]
    if "booleanValue" in field:
        return field["booleanValue"]
    if "blobValue" in field:
        return field["blobValue"]
    if "arrayValue" in field:
        av = field["arrayValue"]
        if "stringValues" in av:
            return av["stringValues"]
        if "longValues" in av:
            return av["longValues"]
        if "doubleValues" in av:
            return av["doubleValues"]
        if "booleanValues" in av:
            return av["booleanValues"]
        return av
    return None


def decode_records(response: dict[str, Any]) -> list[dict[str, Any]]:
    metadata = response.get("columnMetadata") or []
    records = response.get("records") or []
    columns: list[tuple[str, str | None]] = []
    for col in metadata:
        name = col.get("name") or col.get("label") or ""
        type_name = (col.get("typeName") or "").lower() or None
        columns.append((name, type_name))

    rows: list[dict[str, Any]] = []
    for record in records:
        row: dict[str, Any] = {}
        for idx, (col_name, type_name) in enumerate(columns):
            if idx >= len(record):
                break
            if not col_name:
                continue
            row[col_name] = _decode_field(record[idx], type_name=type_name)
        rows.append(row)
    return rows


class RdsDataApiCursor:
    def __init__(self, connection: RdsDataApiConnection) -> None:
        self._connection = connection
        self._rows: list[dict[str, Any]] = []
        self._index = 0
        self.rowcount: int = -1

    def execute(
        self,
        sql: str,
        params: tuple[Any, ...] | list[Any] | dict[str, Any] | None = None,
    ) -> None:
        translated, parameters = translate_sql_and_params(sql, params)
        response = self._connection._execute(translated, parameters)
        self._rows = decode_records(response)
        self._index = 0
        updated = response.get("numberOfRecordsUpdated")
        if updated is not None:
            self.rowcount = int(updated)
        else:
            self.rowcount = len(self._rows)

    def fetchone(self) -> dict[str, Any] | None:
        if self._index >= len(self._rows):
            return None
        row = self._rows[self._index]
        self._index += 1
        return row

    def fetchall(self) -> list[dict[str, Any]]:
        if self._index == 0:
            self._index = len(self._rows)
            return list(self._rows)
        rest = self._rows[self._index :]
        self._index = len(self._rows)
        return rest

    def __enter__(self) -> RdsDataApiCursor:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


@functools.lru_cache(maxsize=4)
def _get_rds_data_client(region_name: str) -> Any:
    import boto3

    return boto3.client("rds-data", region_name=region_name)


class RdsDataApiConnection:
    def __init__(
        self,
        cluster_arn: str,
        secret_arn: str,
        database: str = "aiorg",
        *,
        admin: bool = False,
        client: Any = None,
    ) -> None:
        if client is None:
            client = _get_rds_data_client(os.environ.get("AWS_REGION", "us-east-1"))
        self._client = client
        self._cluster_arn = cluster_arn
        self._secret_arn = secret_arn
        self._database = database
        self._admin = admin
        self._transaction_id: str | None = None
        self._closed = False
        self._begin_transaction()
        if not admin:
            self._execute_sql("SET LOCAL ROLE app_user")

    def _begin_transaction(self) -> None:
        resp = _call_rds_data_api_with_retry(
            "begin_transaction",
            lambda: self._client.begin_transaction(
                resourceArn=self._cluster_arn,
                secretArn=self._secret_arn,
                database=self._database,
            ),
        )
        self._transaction_id = resp["transactionId"]

    def _execute(
        self,
        sql: str,
        parameters: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("connection is closed")
        if self._transaction_id is None:
            self._begin_transaction()
        kwargs: dict[str, Any] = {
            "resourceArn": self._cluster_arn,
            "secretArn": self._secret_arn,
            "database": self._database,
            "transactionId": self._transaction_id,
            "sql": sql,
            "includeResultMetadata": True,
        }
        if parameters:
            kwargs["parameters"] = parameters
        try:
            return _call_rds_data_api_with_retry(
                "execute_statement",
                lambda: self._client.execute_statement(**kwargs),
            )
        except Exception as exc:
            response = getattr(exc, "response", None)
            err: dict[str, Any] = {}
            if isinstance(response, dict):
                err = response.get("Error") or {}
            msg = str(exc)
            err_msg = str(err.get("message") or err.get("Message") or msg)
            sql_state = str(err.get("sqlState") or err.get("SQLState") or "")
            combined = f"{sql_state} {err_msg} {msg}".lower()
            if (
                "23505" in combined
                or "duplicate key value violates unique constraint" in combined
                or "unique constraint" in combined
            ):
                import psycopg.errors

                raise psycopg.errors.UniqueViolation(msg) from exc
            raise

    def _execute_sql(
        self,
        sql: str,
        params: tuple[Any, ...] | list[Any] | None = None,
    ) -> dict[str, Any]:
        translated, parameters = translate_sql_and_params(sql, params)
        return self._execute(translated, parameters)

    def cursor(self) -> RdsDataApiCursor:
        return RdsDataApiCursor(self)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def commit(self) -> None:
        if self._closed or self._transaction_id is None:
            return
        txn = self._transaction_id
        _call_rds_data_api_with_retry(
            "commit_transaction",
            lambda: self._client.commit_transaction(
                resourceArn=self._cluster_arn,
                secretArn=self._secret_arn,
                transactionId=txn,
            ),
        )
        self._transaction_id = None

    def rollback(self) -> None:
        if self._closed or self._transaction_id is None:
            return
        txn = self._transaction_id
        _call_rds_data_api_with_retry(
            "rollback_transaction",
            lambda: self._client.rollback_transaction(
                resourceArn=self._cluster_arn,
                secretArn=self._secret_arn,
                transactionId=txn,
            ),
        )
        self._transaction_id = None

    def close(self) -> None:
        if self._closed:
            return
        if self._transaction_id is not None:
            try:
                self.rollback()
            except Exception:
                self._transaction_id = None
        self._closed = True