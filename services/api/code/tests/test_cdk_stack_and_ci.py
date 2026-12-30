"""CDK synthesis contract tests and CI/compliance guardrails."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
_CDK_ROOT = _REPO_ROOT / "devops/prod/cdk"
for site_dir in (_CDK_ROOT / ".venv/lib").glob("python*/site-packages"):
    if site_dir.is_dir() and str(site_dir) not in sys.path:
        sys.path.append(str(site_dir))
if str(_CDK_ROOT) not in sys.path:
    sys.path.append(str(_CDK_ROOT))

aws_cdk = pytest.importorskip("aws_cdk")

from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks import lambda_bundling
from stacks.aiorg_stack import AIOrgStack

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
    "aiorg-chat-events-auth-lambda",
}

_EXPECTED_ALIAS_LOGICAL_IDS = {
    "WebsiteFormLambdaAliaslive4DB2A4D1",
    "ChatEventsAuthLambdaAliaslive4C6337BA",
    "ApiLambdaAliasliveB7267959",
    "WorkerLambdaAliaslive897388FF",
    "DispatcherLambdaAliaslive17EB043B",
    "MigrateLambdaAliaslive28B65D93",
}

_APPSYNC_EVENTS_ENV_KEYS = (
    "APPSYNC_EVENTS_HTTP_DOMAIN",
    "APPSYNC_EVENTS_REALTIME_DOMAIN",
)

_ISMS_COMPLIANCE_DOCS = (
    "isms_scope.md",
    "asset_inventory.md",
    "risk_register.md",
    "vendor_dpas.md",
    "pitr_restore_drills.md",
)

_DEPRECATED_NODE20_ACTION_SHAS = (
    "11bd71901bbe5b1630ceea73d27597364c9af683",
    "49933ea5288caeca8642d1e84afbd3f7d6820020",
    "a26af69be951a213d495a4c3e4e4022e16d87065",
    "e3dd6a429d7300a6a4c196c26e071d42e0343502",
)

_CDK_BOOTSTRAP_ROLE_ARN = (
    "arn:aws:iam::371544405947:role/cdk-hnb659fds-*-371544405947-us-east-1"
)

_INVALID_S3_CONDITION_KEYS = (
    "s3:PublicAccessBlockConfiguration",
    "s3:x-amz-public-access-block-configuration",
)

_DEPLOYER_ALLOW_ACTIONS = (
    "cloudfront:ListDistributions",
    "ec2:DescribeVpcs",
    "ec2:DescribeNatGateways",
    "rds:DescribeDBClusters",
    "logs:DescribeLogGroups",
    "s3:GetBucketPublicAccessBlock",
    "lambda:CreateAlias",
    "lambda:GetFunctionConfiguration",
    "codedeploy:ListDeploymentGroups",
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
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _assert_workflow_secret_policy(text: str) -> None:
    assert not _AKIA_KEY_RE.search(text)
    assert not _AWS_ENV_ASSIGNMENT_RE.search(text)
    assert not _DCLI_INVOCATION_RE.search(text)


def _seed_lambda_hash_fixture(root: Path) -> None:
    paths = {
        root / "services/api/requirements.txt": "flask==1\npytest==9.2.0\n",
        root / "services/api/code/app.py": "def handler():\n    return {}\n",
        root / "services/api/code/.DS_Store": "junk\n",
        root / "services/api/code/tests/test_dummy.py": "def test_dummy():\n    pass\n",
        root / "services/db/migrations/001_init.sql": "CREATE TABLE t (id int);\n",
        root / "services/ui/code/src/App.tsx": "export default function App() { return null; }\n",
        root / "docs/README.md": "# docs\n",
    }
    for path, content in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _iam_policy_allows_action(policy: dict, action: str) -> bool:
    for statement in policy.get("Statement", []):
        if statement.get("Effect") != "Allow":
            continue
        actions = statement.get("Action", [])
        if isinstance(actions, str):
            actions = [actions]
        if action in actions:
            return True
    return False


def _iam_policy_statement_named(policy: dict, sid: str) -> dict | None:
    for statement in policy.get("Statement", []):
        if statement.get("Sid") == sid:
            return statement
    return None


def _iam_statement_actions(statement: dict) -> list[str]:
    actions = statement.get("Action", [])
    if isinstance(actions, str):
        return [actions]
    return list(actions)


def _iam_statement_resources(statement: dict) -> list[str]:
    resources = statement.get("Resource", [])
    if isinstance(resources, str):
        return [resources]
    return list(resources)


def _lambda_environment_variables(template: Template, function_name: str) -> dict:
    resources = template.to_json()["Resources"]
    for resource in resources.values():
        if resource["Type"] != "AWS::Lambda::Function":
            continue
        props = resource.get("Properties", {})
        if props.get("FunctionName") != function_name:
            continue
        return props.get("Environment", {}).get("Variables", {})
    raise AssertionError(f"missing Lambda function {function_name}")


def _role_default_policy_actions(template: Template, role_logical_id_prefix: str) -> set[str]:
    resources = template.to_json()["Resources"]
    actions: set[str] = set()
    for logical_id, resource in resources.items():
        if resource["Type"] != "AWS::IAM::Policy":
            continue
        if not logical_id.startswith(role_logical_id_prefix):
            continue
        if "DefaultPolicy" not in logical_id:
            continue
        document = resource.get("Properties", {}).get("PolicyDocument", {})
        for statement in document.get("Statement", []):
            if statement.get("Effect") != "Allow":
                continue
            statement_actions = statement.get("Action", [])
            if isinstance(statement_actions, str):
                statement_actions = [statement_actions]
            actions.update(statement_actions)
    assert actions, f"missing default policy for role prefix {role_logical_id_prefix}"
    return actions


def _extract_bash_function(source: str, name: str) -> str:
    match = re.search(
        rf"^(?:function\s+)?{re.escape(name)}\s*\(\)\s*\{{",
        source,
        re.MULTILINE,
    )
    assert match, f"missing bash function {name}"
    start = match.start()
    depth = 0
    i = match.end() - 1
    while i < len(source):
        ch = source[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : i + 1]
        i += 1
    raise AssertionError(f"unterminated bash function {name}")


@pytest.fixture(scope="module", name="aiorg_template")
def _aiorg_template() -> Template:
    app = App(context={"aws:cdk:bundling-stacks": []})
    stack = AIOrgStack(
        app,
        "AIOrgProdStack",
        env=Environment(account="371544405947", region="us-east-1"),
    )
    return Template.from_stack(stack)


@pytest.fixture(name="lambda_hash_repo")
def _lambda_hash_repo(tmp_path: Path) -> Path:
    _seed_lambda_hash_fixture(tmp_path)
    return tmp_path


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

    def test_six_lambdas_live_aliases_and_codedeploy(self, aiorg_template: Template) -> None:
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

        aiorg_template.resource_count_is("AWS::Lambda::Alias", 6)
        live_aliases = [
            resource["Properties"]
            for resource in resources.values()
            if resource["Type"] == "AWS::Lambda::Alias"
        ]
        assert len(live_aliases) == 6
        assert all(alias.get("Name") == "live" for alias in live_aliases)

        codedeploy_groups = [
            resource
            for resource in resources.values()
            if resource["Type"] == "AWS::CodeDeploy::DeploymentGroup"
        ]
        assert codedeploy_groups

    def test_live_alias_logical_ids_and_no_update_policy(
        self, aiorg_template: Template
    ) -> None:
        resources = aiorg_template.to_json()["Resources"]
        alias_resources = {
            lid: resource
            for lid, resource in resources.items()
            if resource["Type"] == "AWS::Lambda::Alias"
        }
        assert set(alias_resources) == _EXPECTED_ALIAS_LOGICAL_IDS
        for resource in alias_resources.values():
            assert resource.get("Properties", {}).get("Name") == "live"
            assert resource.get("UpdatePolicy") is None

    def test_lambda_bootstrap_versions_retained(self, aiorg_template: Template) -> None:
        resources = aiorg_template.to_json()["Resources"]
        versions = {
            lid: resource
            for lid, resource in resources.items()
            if resource["Type"] == "AWS::Lambda::Version"
        }
        assert len(versions) == 6
        for lid, resource in versions.items():
            assert "BootstrapVersion" in lid
            assert "CurrentVersion" not in lid
            assert resource.get("DeletionPolicy") == "Retain"
            assert resource.get("UpdateReplacePolicy") == "Retain"

    def test_chat_events_appsync_api_channel_and_auth_permission(
        self, aiorg_template: Template
    ) -> None:
        aiorg_template.has_resource_properties(
            "AWS::AppSync::Api",
            {
                "Name": "aiorg-prod-chat-events",
                "EventConfig": Match.object_like(
                    {
                        "ConnectionAuthModes": [{"AuthType": "AWS_LAMBDA"}],
                        "DefaultPublishAuthModes": [{"AuthType": "AWS_IAM"}],
                        "DefaultSubscribeAuthModes": [{"AuthType": "AWS_LAMBDA"}],
                        "AuthProviders": Match.array_with(
                            [
                                Match.object_like({"AuthType": "AWS_IAM"}),
                                Match.object_like(
                                    {
                                        "AuthType": "AWS_LAMBDA",
                                        "LambdaAuthorizerConfig": Match.object_like(
                                            {
                                                "AuthorizerResultTtlInSeconds": 300,
                                                "AuthorizerUri": {
                                                    "Ref": "ChatEventsAuthLambdaAliaslive4C6337BA"
                                                },
                                            }
                                        ),
                                    }
                                ),
                            ]
                        ),
                    }
                ),
            },
        )
        aiorg_template.has_resource_properties(
            "AWS::AppSync::ChannelNamespace",
            {"Name": "chat"},
        )
        aiorg_template.has_resource_properties(
            "AWS::Lambda::Permission",
            {
                "Principal": "appsync.amazonaws.com",
                "Action": "lambda:InvokeFunction",
                "FunctionName": {"Ref": "ChatEventsAuthLambdaAliaslive4C6337BA"},
            },
        )

    def test_appsync_events_env_vars_api_worker_not_auth_lambda(
        self, aiorg_template: Template
    ) -> None:
        for function_name in ("aiorg-api-lambda", "aiorg-worker-lambda"):
            env = _lambda_environment_variables(aiorg_template, function_name)
            for key in _APPSYNC_EVENTS_ENV_KEYS:
                assert key in env, f"{function_name} missing {key}"
        auth_env = _lambda_environment_variables(
            aiorg_template, "aiorg-chat-events-auth-lambda"
        )
        for key in _APPSYNC_EVENTS_ENV_KEYS:
            assert key not in auth_env

    def test_worker_role_grants_appsync_publish_api_role_does_not(
        self, aiorg_template: Template
    ) -> None:
        api_actions = _role_default_policy_actions(aiorg_template, "ApiLambdaRole")
        worker_actions = _role_default_policy_actions(aiorg_template, "WorkerLambdaRole")
        assert "sqs:SendMessage" in api_actions
        assert not any(action.startswith("appsync:") for action in api_actions)
        assert "appsync:EventPublish" in worker_actions

    def test_chat_events_stack_outputs(self, aiorg_template: Template) -> None:
        outputs = aiorg_template.to_json().get("Outputs", {})
        assert "ChatEventsHttpDomain" in outputs
        assert "ChatEventsRealtimeDomain" in outputs

    def test_api_lambda_asset_hash_is_sha256_hex(self, lambda_hash_repo: Path) -> None:
        digest = lambda_bundling.compute_api_lambda_asset_hash(repo_root=lambda_hash_repo)
        assert isinstance(digest, str)
        assert _SHA256_HEX_RE.fullmatch(digest)

    @pytest.mark.parametrize(
        "relative_path,mutator",
        [
            ("services/ui/code/src/App.tsx", lambda p: p.write_text("export default 1;\n")),
            ("docs/README.md", lambda p: p.write_text("# changed\n")),
            (
                "services/api/code/tests/test_dummy.py",
                lambda p: p.write_text("def test_other(): pass\n"),
            ),
            ("services/api/code/.DS_Store", lambda p: p.write_text("changed\n")),
        ],
    )
    def test_api_lambda_asset_hash_ignores_out_of_scope_paths(
        self,
        lambda_hash_repo: Path,
        relative_path: str,
        mutator,
    ) -> None:
        baseline = lambda_bundling.compute_api_lambda_asset_hash(repo_root=lambda_hash_repo)
        target = lambda_hash_repo / relative_path
        mutator(target)
        assert lambda_bundling.compute_api_lambda_asset_hash(repo_root=lambda_hash_repo) == baseline

    @pytest.mark.parametrize(
        "relative_path,mutator",
        [
            ("services/api/requirements.txt", lambda p: p.write_text("requests==2\n")),
            ("services/api/code/app.py", lambda p: p.write_text("def handler(): return 1\n")),
            (
                "services/db/migrations/001_init.sql",
                lambda p: p.write_text("CREATE TABLE u (id int);\n"),
            ),
        ],
    )
    def test_api_lambda_asset_hash_changes_for_in_scope_paths(
        self,
        lambda_hash_repo: Path,
        relative_path: str,
        mutator,
    ) -> None:
        baseline = lambda_bundling.compute_api_lambda_asset_hash(repo_root=lambda_hash_repo)
        target = lambda_hash_repo / relative_path
        mutator(target)
        assert lambda_bundling.compute_api_lambda_asset_hash(repo_root=lambda_hash_repo) != baseline

    def test_local_api_lambda_bundling_copies_and_excludes(
        self, lambda_hash_repo: Path, tmp_path: Path
    ) -> None:
        out_dir = tmp_path / "bundle"
        bundler = lambda_bundling.LocalApiLambdaBundling(lambda_hash_repo)
        with patch.object(lambda_bundling.subprocess, "run") as mock_run:
            assert bundler.try_bundle(str(out_dir)) is True
            mock_run.assert_called_once()
            cmd = mock_run.call_args.args[0]
            assert "--platform" in cmd and "manylinux2014_x86_64" in cmd
            assert "--only-binary=:all:" in cmd
        assert (out_dir / "app.py").is_file()
        assert (out_dir / "migrations" / "001_init.sql").is_file()
        assert not (out_dir / "tests").exists()
        assert not (out_dir / ".DS_Store").exists()

    def test_no_litellm_in_requirements_or_lambda_bundling(self) -> None:
        for rel in (
            "services/api/requirements.txt",
            "services/worker/requirements.txt",
            "devops/prod/cdk/stacks/lambda_bundling.py",
        ):
            assert "litellm" not in (_REPO_ROOT / rel).read_text(encoding="utf-8")

    def test_local_api_lambda_bundling_logs_and_returns_false_on_error(
        self, lambda_hash_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out_dir = tmp_path / "bundle_fail"
        bundler = lambda_bundling.LocalApiLambdaBundling(lambda_hash_repo)
        with patch.object(
            lambda_bundling.subprocess,
            "run",
            side_effect=subprocess.CalledProcessError(1, ["pip"]),
        ):
            assert bundler.try_bundle(str(out_dir)) is False
        assert "Local bundling failed" in capsys.readouterr().err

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


class TestIamAndDeployScripts:
    @pytest.mark.parametrize(
        "policy_path",
        [
            _REPO_ROOT / "devops/prod/iam/provisioner-policy.json",
            _REPO_ROOT / "devops/prod/iam/deployer-policy.json",
            _REPO_ROOT / "devops/prod/iam/permissions-boundary.json",
        ],
    )
    def test_iam_policy_json_is_valid(self, policy_path: Path) -> None:
        text = policy_path.read_text(encoding="utf-8")
        json.loads(text)

    def test_provisioner_policy_allows_appsync_provisioning(self) -> None:
        policy = json.loads(
            (_REPO_ROOT / "devops/prod/iam/provisioner-policy.json").read_text(
                encoding="utf-8"
            )
        )
        infra = _iam_policy_statement_named(policy, "ProvisionAiorgInfra")
        assert infra is not None
        assert "appsync:*" in _iam_statement_actions(infra)

    def test_permissions_boundary_allows_appsync_support_reads(self) -> None:
        policy = json.loads(
            (_REPO_ROOT / "devops/prod/iam/permissions-boundary.json").read_text(
                encoding="utf-8"
            )
        )
        reads = _iam_policy_statement_named(policy, "AllowUntaggedSupportReads")
        assert reads is not None
        actions = set(_iam_statement_actions(reads))
        assert "appsync:ListApis" in actions
        assert "appsync:GetApi" in actions

    def test_deployer_policy_chat_events_auth_and_appsync_guards(self) -> None:
        policy = json.loads(
            (_REPO_ROOT / "devops/prod/iam/deployer-policy.json").read_text(encoding="utf-8")
        )
        publish = _iam_policy_statement_named(policy, "PublishLambdaVersionsAndShiftLiveAliases")
        assert publish is not None
        resources = _iam_statement_resources(publish)
        assert any("aiorg-chat-events-auth-lambda" in arn for arn in resources)

        support_reads = _iam_policy_statement_named(
            policy, "AllowDeployAndVerifySupportReads"
        )
        assert support_reads is not None
        support_actions = set(_iam_statement_actions(support_reads))
        assert "appsync:ListApis" in support_actions
        assert "appsync:GetApi" in support_actions

        deny = _iam_policy_statement_named(policy, "DenyInfraProvisioning")
        assert deny is not None
        deny_actions = set(_iam_statement_actions(deny))
        assert "appsync:Create*" in deny_actions
        assert "appsync:Delete*" in deny_actions
        assert "appsync:Update*" in deny_actions

    def test_provisioner_policy_assumes_cdk_bootstrap_roles(self) -> None:
        policy = json.loads(
            (_REPO_ROOT / "devops/prod/iam/provisioner-policy.json").read_text(
                encoding="utf-8"
            )
        )
        assert _iam_policy_allows_action(policy, "sts:AssumeRole")
        assert _iam_policy_allows_action(policy, "sts:TagSession")
        found_arn = False
        for statement in policy.get("Statement", []):
            resources = statement.get("Resource", [])
            if isinstance(resources, str):
                resources = [resources]
            if _CDK_BOOTSTRAP_ROLE_ARN in resources:
                found_arn = True
        assert found_arn

    @pytest.mark.parametrize(
        "policy_path",
        [
            _REPO_ROOT / "devops/prod/iam/provisioner-policy.json",
            _REPO_ROOT / "devops/prod/iam/permissions-boundary.json",
        ],
    )
    def test_iam_policies_exclude_invalid_s3_condition_keys(self, policy_path: Path) -> None:
        text = policy_path.read_text(encoding="utf-8")
        for key in _INVALID_S3_CONDITION_KEYS:
            assert key not in text

    def test_deployer_policy_read_actions_and_deny_shape(self) -> None:
        policy = json.loads(
            (_REPO_ROOT / "devops/prod/iam/deployer-policy.json").read_text(encoding="utf-8")
        )
        for action in _DEPLOYER_ALLOW_ACTIONS:
            assert _iam_policy_allows_action(policy, action)
        deny = _iam_policy_statement_named(policy, "DenyInfraProvisioning")
        assert deny is not None
        deny_actions = deny.get("Action", [])
        if isinstance(deny_actions, str):
            deny_actions = [deny_actions]
        assert "rds:*" not in deny_actions
        assert "ec2:*" not in deny_actions

    def test_deployer_policy_does_not_grant_object_access_to_blobs_or_logs(self) -> None:
        policy = json.loads(
            (_REPO_ROOT / "devops/prod/iam/deployer-policy.json").read_text(encoding="utf-8")
        )
        object_actions = {"s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:GetObjectVersion"}
        for statement in policy.get("Statement", []):
            if statement.get("Effect") != "Allow":
                continue
            actions = statement.get("Action", [])
            if isinstance(actions, str):
                actions = [actions]
            if not (set(actions) & object_actions):
                continue
            resources = statement.get("Resource", [])
            if isinstance(resources, str):
                resources = [resources]
            for arn in resources:
                assert "aiorg-blobs-prod-" not in arn
                assert "aiorg-logs-prod-" not in arn

    def test_bootstrap_iam_deletes_policy_version_before_create(self) -> None:
        text = (_REPO_ROOT / "devops/prod/bootstrap_iam.sh").read_text(encoding="utf-8")
        fn = _extract_bash_function(text, "ensure_boundary_policy")
        delete_pos = fn.find("delete-policy-version")
        create_pos = fn.find("create-policy-version")
        assert delete_pos != -1 and create_pos != -1
        assert delete_pos < create_pos

    @pytest.mark.parametrize(
        "script_path",
        [
            _REPO_ROOT / "devops/prod/deploy.sh",
            _REPO_ROOT / "devops/prod/verify.sh",
            _REPO_ROOT / "devops/prod/bootstrap_iam.sh",
        ],
    )
    def test_deploy_scripts_pass_bash_syntax_check(self, script_path: Path) -> None:
        result = subprocess.run(
            ["bash", "-n", str(script_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    def test_deploy_sh_runs_schema_before_backend_shift(self) -> None:
        text = (_REPO_ROOT / "devops/prod/deploy.sh").read_text(encoding="utf-8")
        main_match = re.search(
            r"^main\(\)\s*\{.*^\}",
            text,
            re.MULTILINE | re.DOTALL,
        )
        assert main_match
        main_body = main_match.group(0)
        schema_pos = main_body.find("if step_enabled schema; then run_schema; fi")
        backend_pos = main_body.find(
            "if step_enabled backend; then run_backend_shift; fi"
        )
        assert schema_pos != -1 and backend_pos != -1
        assert schema_pos < backend_pos

    def test_run_backend_shift_shifts_chat_events_auth_lambda(self) -> None:
        text = (_REPO_ROOT / "devops/prod/deploy.sh").read_text(encoding="utf-8")
        fn = _extract_bash_function(text, "run_backend_shift")
        assert 'shift_lambda_live "aiorg-chat-events-auth-lambda" atomic' in fn

    def test_verify_sh_lists_chat_events_auth_and_appsync_api(self) -> None:
        text = (_REPO_ROOT / "devops/prod/verify.sh").read_text(encoding="utf-8")
        assert "aiorg-chat-events-auth-lambda" in text
        assert "aiorg-prod-chat-events" in text

    def test_run_schema_publishes_migrate_before_live_invoke(self) -> None:
        text = (_REPO_ROOT / "devops/prod/deploy.sh").read_text(encoding="utf-8")
        fn = _extract_bash_function(text, "run_schema")
        shift_pos = fn.find('shift_lambda_live "aiorg-migrate-lambda" atomic')
        invoke_pos = fn.find("invoke_migrate_lambda")
        assert shift_pos != -1 and invoke_pos != -1
        assert shift_pos < invoke_pos
        invoke_fn = _extract_bash_function(text, "invoke_migrate_lambda")
        assert "aiorg-migrate-lambda:live" in invoke_fn

    def test_run_frontends_caches_cloudfront_distributions_before_publish_spa(self) -> None:
        text = (_REPO_ROOT / "devops/prod/deploy.sh").read_text(encoding="utf-8")
        fn = _extract_bash_function(text, "run_frontends")
        cache_pos = fn.find('CF_DISTRIBUTIONS_JSON="$(aws cloudfront list-distributions')
        publish_pos = fn.find("publish_spa ")
        assert cache_pos != -1 and publish_pos != -1
        assert cache_pos < publish_pos

    def test_deploy_dry_run_orders_schema_before_backend(self) -> None:
        result = subprocess.run(
            [
                "bash",
                str(_REPO_ROOT / "devops/prod/deploy.sh"),
                "--dry-run",
                "--skip-checks",
                "--steps",
                "schema,backend,frontends,verify",
            ],
            capture_output=True,
            text=True,
            check=False,
            cwd=str(_REPO_ROOT),
        )
        assert result.returncode == 0, result.stderr + result.stdout
        out = result.stdout
        schema_pos = out.find("Step 3: schema")
        backend_pos = out.find("Step 4: backend rolling shift")
        assert schema_pos != -1 and backend_pos != -1
        assert schema_pos < backend_pos

    def test_codedeploy_appspec_json_versions(self) -> None:
        deploy_sh = (_REPO_ROOT / "devops/prod/deploy.sh").read_text(encoding="utf-8")
        fn_source = _extract_bash_function(deploy_sh, "codedeploy_appspec")
        script = f"{fn_source}\ncodedeploy_appspec \"aiorg-api-lambda\" \"live\" \"13\" \"14\"\n"
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        props = payload["Resources"][0]["aiorg-api-lambda"]["Properties"]
        assert props["CurrentVersion"] == "13"
        assert props["TargetVersion"] == "14"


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

    @pytest.mark.parametrize(
        "workflow",
        [
            _REPO_ROOT / ".github/workflows/pr-checks.yml",
            _REPO_ROOT / ".github/workflows/deploy.yml",
        ],
    )
    def test_workflows_exclude_deprecated_node20_action_shas(self, workflow: Path) -> None:
        text = workflow.read_text(encoding="utf-8")
        for sha in _DEPRECATED_NODE20_ACTION_SHAS:
            assert sha not in text, f"deprecated Node 20 action SHA present in {workflow}: {sha}"

    def test_deploy_workflow_enables_npm_and_pip_caching(self) -> None:
        text = (_REPO_ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        assert "cache: npm" in text
        assert "cache: pip" in text

    @pytest.mark.parametrize(
        "workflow",
        [
            _REPO_ROOT / ".github/workflows/pr-checks.yml",
            _REPO_ROOT / ".github/workflows/deploy.yml",
        ],
    )
    def test_workflows_synth_with_venv_path_and_clean_cdk_cli(self, workflow: Path) -> None:
        text = workflow.read_text(encoding="utf-8")
        assert "python devops/prod/cdk/app.py" not in text
        assert "AIORG_CDK_SKIP_BUNDLING_DEPS" not in text
        assert "-c aws:" not in text and "-c 'aws:" not in text
        assert 'export PATH="$PWD/devops/prod/cdk/.venv/bin:$PATH"' in text
        assert "cdk synth --no-lookups --quiet" in text

    def test_dependabot_groups_all_ecosystems(self) -> None:
        path = _REPO_ROOT / ".github/dependabot.yml"
        assert path.is_file()
        yaml = pytest.importorskip("yaml")
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        updates = config.get("updates", [])
        assert len(updates) == 5
        for entry in updates:
            assert "groups" in entry and entry["groups"]


class TestIsmsComplianceDocs:
    @pytest.mark.parametrize("doc_name", _ISMS_COMPLIANCE_DOCS)
    def test_compliance_doc_present(self, doc_name: str) -> None:
        path = _REPO_ROOT / "docs/compliance" / doc_name
        assert path.is_file(), f"missing compliance doc: {path}"