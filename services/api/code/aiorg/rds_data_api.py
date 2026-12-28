"""AWS RDS Data API adapter matching the psycopg connection/cursor surface."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from botocore.exceptions import ClientError
from psycopg.types.json import Jsonb

_ANY_PARAM_RE = re.compile(r"\bany\s*\(\s*:(p\d+)\s*\)", re.IGNORECASE)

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
    if use_array and isinstance(value, (list, tuple)):
        string_values = [str(item) for item in value]
        param["value"] = {"arrayValue": {"stringValues": string_values}}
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
        param["value"] = {"stringValue": str(value), "typeHint": "DECIMAL"}
        return param
    if isinstance(value, UUID):
        param["value"] = {"stringValue": str(value), "typeHint": "UUID"}
        return param
    if isinstance(value, Jsonb):
        obj = value.obj if hasattr(value, "obj") else value
        param["value"] = {
            "stringValue": json.dumps(obj, default=str),
            "typeHint": "JSON",
        }
        return param
    if isinstance(value, (dict, list, tuple)):
        param["value"] = {
            "stringValue": json.dumps(value, default=str),
            "typeHint": "JSON",
        }
        return param
    if isinstance(value, datetime):
        param["value"] = {"stringValue": value.isoformat(), "typeHint": "TIMESTAMP"}
        return param
    if isinstance(value, date):
        param["value"] = {"stringValue": value.isoformat(), "typeHint": "DATE"}
        return param
    param["value"] = {"stringValue": str(value)}
    return param


def translate_sql_and_params(
    sql: str,
    params: tuple[Any, ...] | list[Any] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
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
    parameters: list[dict[str, Any]] = []
    for idx, value in enumerate(values):
        name = f"p{idx}"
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
        params: tuple[Any, ...] | list[Any] | None = None,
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
            import boto3

            client = boto3.client(
                "rds-data",
                region_name=os.environ.get("AWS_REGION", "us-east-1"),
            )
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
        return _call_rds_data_api_with_retry(
            "execute_statement",
            lambda: self._client.execute_statement(**kwargs),
        )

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