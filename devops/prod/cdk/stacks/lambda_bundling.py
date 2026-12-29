from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import jsii
from aws_cdk import (
    AssetHashType,
    BundlingOptions,
    ILocalBundling,
    aws_lambda as lambda_,
)

_API_CODE_EXCLUDED_DIRS = frozenset({"tests", "__pycache__", ".pytest_cache"})
_API_CODE_EXCLUDED_SUFFIXES = (".pyc", ".pyo")
_MIGRATIONS_EXCLUDED_DIRS = frozenset({"__pycache__"})


def _iter_api_code_files(repo_root: Path) -> list[tuple[str, Path]]:
    api_code_dir = repo_root / "services/api/code"
    if not api_code_dir.is_dir():
        return []
    files: list[tuple[str, Path]] = []
    for path in api_code_dir.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(api_code_dir)
        parts = rel.parts
        if (
            any(part in _API_CODE_EXCLUDED_DIRS or part.startswith(".") for part in parts)
            or path.name.endswith(_API_CODE_EXCLUDED_SUFFIXES)
        ):
            continue
        files.append((rel.as_posix(), path))
    files.sort(key=lambda item: item[0])
    return files


def _iter_migration_files(repo_root: Path) -> list[tuple[str, Path]]:
    migrations_dir = repo_root / "services/db/migrations"
    if not migrations_dir.is_dir():
        return []
    files: list[tuple[str, Path]] = []
    for path in migrations_dir.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(migrations_dir)
        if any(part in _MIGRATIONS_EXCLUDED_DIRS or part.startswith(".") for part in rel.parts):
            continue
        files.append((rel.as_posix(), path))
    files.sort(key=lambda item: item[0])
    return files


def _filtered_api_requirements(repo_root: Path) -> list[str]:
    req_src = repo_root / "services/api/requirements.txt"
    filtered: list[str] = []
    for line in req_src.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("#")
            or stripped.startswith("pytest")
            or stripped.startswith("uvicorn")
        ):
            continue
        filtered.append(line)
    return filtered


def compute_api_lambda_asset_hash(repo_root: Path) -> str:
    """Compute a deterministic SHA-256 over the exact inputs of the API Lambda bundle."""
    entries: list[tuple[str, Path]] = []

    req_path = repo_root / "services/api/requirements.txt"
    if req_path.is_file():
        entries.append(("services/api/requirements.txt", req_path))

    for rel, path in _iter_api_code_files(repo_root):
        entries.append((f"services/api/code/{rel}", path))

    for rel, path in _iter_migration_files(repo_root):
        entries.append((f"services/db/migrations/{rel}", path))

    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for rel_path, path in entries:
        digest.update(rel_path.encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def copy_api_lambda_sources(repo_root: Path, output_dir: Path) -> None:
    """Copy API source and DB migrations into ``output_dir`` using the canonical file set."""
    for rel, src in _iter_api_code_files(repo_root):
        dst = output_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    for rel, src in _iter_migration_files(repo_root):
        dst = output_dir / "migrations" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


@jsii.implements(ILocalBundling)
class LocalApiLambdaBundling:
    """Install Linux x86_64 wheels locally and copy sources; fall back to Docker on error."""

    def __init__(self, repo_root: Path) -> None:
        self._repo_root = repo_root

    def try_bundle(self, output_dir: str, *, image: Any = None, **kwargs: Any) -> bool:
        try:
            out_path = Path(output_dir)
            out_path.mkdir(parents=True, exist_ok=True)
            filtered_reqs = _filtered_api_requirements(self._repo_root)
            if filtered_reqs:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    req_file = Path(tmp_dir) / "requirements.txt"
                    req_file.write_text("\n".join(filtered_reqs) + "\n", encoding="utf-8")
                    subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "pip",
                            "install",
                            "--platform",
                            "manylinux2014_x86_64",
                            "--platform",
                            "manylinux_2_28_x86_64",
                            "--implementation",
                            "cp",
                            "--python-version",
                            "3.12",
                            "--only-binary=:all:",
                            "-r",
                            str(req_file),
                            "-t",
                            str(out_path),
                            "--quiet",
                        ],
                        check=True,
                    )
            shutil.rmtree(out_path / "litellm" / "proxy", ignore_errors=True)
            shutil.rmtree(out_path / "hf_xet", ignore_errors=True)
            for cache_dir in list(out_path.rglob("__pycache__")):
                shutil.rmtree(cache_dir, ignore_errors=True)
            copy_api_lambda_sources(self._repo_root, out_path)
            return True
        except Exception as exc:
            print(
                f"[lambda_bundling] Local bundling failed, falling back to Docker: {exc}",
                file=sys.stderr,
            )
            return False


def bundled_api_lambda_code(repo_root: Path) -> lambda_.Code:
    """Install API Python deps into the Lambda asset (linux/amd64; matches x86_64 Lambdas)."""
    return lambda_.Code.from_asset(
        str(repo_root),
        asset_hash=compute_api_lambda_asset_hash(repo_root),
        asset_hash_type=AssetHashType.CUSTOM,
        bundling=BundlingOptions(
            image=lambda_.Runtime.PYTHON_3_12.bundling_image,
            platform="linux/amd64",
            environment={"PIP_CACHE_DIR": "/tmp/pip-cache"},
            local=LocalApiLambdaBundling(repo_root),
            command=[
                "bash",
                "-c",
                "grep -Ev '^pytest|^uvicorn|^#|^\\s*$' services/api/requirements.txt "
                "| pip install -r /dev/stdin -t /asset-output && "
                "rm -rf /asset-output/litellm/proxy /asset-output/hf_xet && "
                "cp -au services/api/code/. /asset-output/ && "
                "mkdir -p /asset-output/migrations && "
                "cp -au services/db/migrations/. /asset-output/migrations/ && "
                "find /asset-output -type d \\( -name tests -o -name __pycache__ -o -name .pytest_cache \\) -prune -exec rm -rf {} + && "
                "find /asset-output -mindepth 1 \\( -name '*.pyc' -o -name '*.pyo' -o -name '.*' \\) -delete",
            ],
        ),
    )


def ensure_website_lambda_asset(lambda_asset_dir: Path) -> None:
    """Create a minimal website form proxy asset for offline ``cdk synth``."""
    lambda_asset_dir.mkdir(parents=True, exist_ok=True)
    handler_path = lambda_asset_dir / "website_form_proxy.py"
    if not handler_path.exists():
        handler_path.write_text(
            "def handler(event, context):\n"
            '    return {"statusCode": 503, "body": "form proxy not configured"}\n',
            encoding="utf-8",
        )
