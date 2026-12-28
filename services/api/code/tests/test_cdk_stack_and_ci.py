"""CDK synthesis contract tests and CI/compliance guardrails."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
_CDK_ROOT = _REPO_ROOT / "devops/prod/cdk"
_CDK_VENV_SITE = _CDK_ROOT / ".venv/lib/python3.10/site-packages"
if _CDK_VENV_SITE.is_dir() and str(_CDK_VENV_SITE) not in sys.path:
    sys.path.append(str(_CDK_VENV_SITE))

aws_cdk = pytest.importorskip("aws_cdk")

from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

_STACK_SPEC = importlib.util.spec_from_file_location(
    "aiorg_stack", _CDK_ROOT / "stacks/aiorg_stack.py"
)
assert _STACK_SPEC and _STACK_SPEC.loader
_STACK_MOD = importlib.util.module_from_spec(_STACK_SPEC)
_STACK_SPEC.loader.exec_module(_STACK_MOD)
AIOrgStack = _STACK_MOD.AIOrgStack

_EXPECTED_BUCKETS = {
    "aiorg-website-prod-371544405947",
    "aiorg-ui-prod-371544405947",
    "aiorg-backoffice-prod-371544405947",
    "aiorg-blobs-prod-371544405947",
    "aiorg-logs-prod-371544405947",
}

_EXPECTED_LAMBDAS = {
    "aiorg-api-lambda",
    "aiorg-worker-lambda",
    "aiorg-dispatcher-lambda",
    "aiorg-migrate-lambda",
    "aiorg-website-form-lambda",
}

_ISMS_COMPLIANCE_DOCS = (
    "isms_scope.md",
    "asset_inventory.md",
    "risk_register.md",
    "vendor_dpas.md",
    "pitr_restore_drills.md",
)

_ACTION_SHA_RE = re.compile(
    r"uses:\s*(?:[\w.-]+/)?[\w./-]+@[0-9a-f]{40}\b",
    re.MULTILINE,
)
_AKIA_KEY_RE = re.compile(r"AKIA[0-9A-Z]{16}")
_AWS_ENV_ASSIGNMENT_RE = re.compile(
    r"(?m)^\s*AWS_(?:ACCESS_KEY_ID|SECRET_ACCESS_KEY):\s+\S+"
)
_DCLI_INVOCATION_RE = re.compile(r"(?m)^\s*-\s*run:.*\bdcli\s+(?:exec|read)\b")


def _assert_workflow_secret_policy(text: str) -> None:
    assert not _AKIA_KEY_RE.search(text)
    assert not _AWS_ENV_ASSIGNMENT_RE.search(text)
    assert not _DCLI_INVOCATION_RE.search(text)


@pytest.fixture(scope="module", name="aiorg_template")
def _aiorg_template() -> Template:
    app = App()
    stack = AIOrgStack(
        app,
        "AIOrgProdStack",
        env=Environment(account="371544405947", region="us-east-1"),
    )
    return Template.from_stack(stack)


class TestAIOrgCdkStack:
    def test_five_private_s3_buckets(self, aiorg_template: Template) -> None:
        aiorg_template.resource_count_is("AWS::S3::Bucket", 5)
        for bucket_name in _EXPECTED_BUCKETS:
            aiorg_template.has_resource_properties(
                "AWS::S3::Bucket",
                {
                    "BucketName": bucket_name,
                    "PublicAccessBlockConfiguration": {
                        "BlockPublicAcls": True,
                        "BlockPublicPolicy": True,
                        "IgnorePublicAcls": True,
                        "RestrictPublicBuckets": True,
                    },
                },
            )

    def test_three_cloudfront_distributions_spa_function_no_index_fallback(
        self, aiorg_template: Template
    ) -> None:
        aiorg_template.resource_count_is("AWS::CloudFront::Distribution", 3)
        aiorg_template.resource_count_is("AWS::CloudFront::Function", 1)
        resources = aiorg_template.to_json()["Resources"]
        for resource in resources.values():
            if resource["Type"] != "AWS::CloudFront::Distribution":
                continue
            custom_errors = resource.get("Properties", {}).get("DistributionConfig", {}).get(
                "CustomErrorResponses", []
            )
            assert custom_errors in ([], None)
            for entry in custom_errors or []:
                assert not (
                    entry.get("ErrorCode") in {403, 404}
                    and entry.get("ResponseCode") == 200
                    and entry.get("ResponsePagePath") == "/index.html"
                )

    def test_zero_nat_gateways(self, aiorg_template: Template) -> None:
        aiorg_template.resource_count_is("AWS::EC2::NatGateway", 0)

    def test_aurora_data_api_and_backup_settings(self, aiorg_template: Template) -> None:
        aiorg_template.has_resource_properties(
            "AWS::RDS::DBCluster",
            {
                "EnableHttpEndpoint": True,
                "StorageEncrypted": True,
                "DeletionProtection": True,
                "BackupRetentionPeriod": 7,
            },
        )

    def test_five_lambdas_live_aliases_and_codedeploy(self, aiorg_template: Template) -> None:
        resources = aiorg_template.to_json()["Resources"]
        lambda_names = {
            props.get("FunctionName")
            for props in (
                resource["Properties"]
                for resource in resources.values()
                if resource["Type"] == "AWS::Lambda::Function"
            )
            if props.get("FunctionName") in _EXPECTED_LAMBDAS
        }
        assert lambda_names == _EXPECTED_LAMBDAS

        aiorg_template.resource_count_is("AWS::Lambda::Alias", 5)
        live_aliases = [
            resource["Properties"]
            for resource in resources.values()
            if resource["Type"] == "AWS::Lambda::Alias"
        ]
        assert len(live_aliases) == 5
        assert all(alias.get("Name") == "live" for alias in live_aliases)

        codedeploy_groups = [
            resource
            for resource in resources.values()
            if resource["Type"] == "AWS::CodeDeploy::DeploymentGroup"
        ]
        assert codedeploy_groups

    def test_security_audit_log_group_retention(self, aiorg_template: Template) -> None:
        aiorg_template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {"LogGroupName": "aiorg-prod-security-audit", "RetentionInDays": 365},
        )

    def test_sns_alerts_and_monthly_budget(self, aiorg_template: Template) -> None:
        aiorg_template.has_resource_properties(
            "AWS::SNS::Topic",
            {"TopicName": "aiorg-prod-alerts"},
        )
        aiorg_template.has_resource_properties(
            "AWS::Budgets::Budget",
            {
                "Budget": Match.object_like(
                    {
                        "BudgetName": "aiorg-prod-monthly",
                        "BudgetLimit": {"Amount": 50, "Unit": "USD"},
                    }
                )
            },
        )


class TestGithubWorkflows:
    @pytest.mark.parametrize(
        "workflow",
        [
            _REPO_ROOT / ".github/workflows/pr-checks.yml",
            _REPO_ROOT / ".github/workflows/deploy.yml",
        ],
    )
    def test_workflow_exists_and_is_sha_pinned(self, workflow: Path) -> None:
        assert workflow.is_file(), f"missing workflow: {workflow}"
        text = workflow.read_text(encoding="utf-8")
        uses_lines = [line for line in text.splitlines() if line.strip().startswith("uses:")]
        assert uses_lines, f"no uses: entries in {workflow}"
        for line in uses_lines:
            assert _ACTION_SHA_RE.search(line), f"unpinned action line: {line.strip()}"
        _assert_workflow_secret_policy(text)


class TestIsmsComplianceDocs:
    @pytest.mark.parametrize("doc_name", _ISMS_COMPLIANCE_DOCS)
    def test_compliance_doc_present(self, doc_name: str) -> None:
        path = _REPO_ROOT / "docs/compliance" / doc_name
        assert path.is_file(), f"missing compliance doc: {path}"