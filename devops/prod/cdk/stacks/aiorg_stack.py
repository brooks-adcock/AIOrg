from __future__ import annotations

import hashlib
import os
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
    CfnOutput,
    ILocalBundling,
    Duration,
    RemovalPolicy,
    Stack,
    Tags,
    Token,
    aws_apigatewayv2 as apigwv2,
    aws_budgets as budgets,
    aws_ce as ce,
    aws_certificatemanager as acm,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cloudwatch as cloudwatch,
    aws_cloudwatch_actions as cw_actions,
    aws_codedeploy as codedeploy,
    aws_ec2 as ec2,
    aws_events as events,
    aws_events_targets as event_targets,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_lambda_event_sources as lambda_event_sources,
    aws_logs as logs,
    aws_rds as rds,
    aws_route53 as route53,
    aws_route53_targets as route53_targets,
    aws_s3 as s3,
    aws_sns as sns,
    aws_sns_subscriptions as sns_subs,
    aws_sqs as sqs,
)
from constructs import Construct

_STACK_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _STACK_DIR.parent.parent.parent.parent
_API_SERVICE_DIR = _REPO_ROOT / "services/api"
_LAMBDA_ASSET_DIR = _STACK_DIR.parent.parent / "lambda"


def _load_prod_env_defaults() -> dict[str, str]:
    env_path = Path(__file__).resolve().parents[2] / ".env"
    result: dict[str, str] = {}
    if not env_path.is_file():
        return result
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key or value.startswith("dl://") or value.startswith("{{"):
            continue
        result[key] = value
    return result


_PROD_ENV_DEFAULTS = _load_prod_env_defaults()


def _env_or_prod_default(key: str, fallback: str = "") -> str:
    val = os.environ.get(key)
    if val is not None and val.strip():
        return val.strip()
    return _PROD_ENV_DEFAULTS.get(key, fallback)


def _compute_api_lambda_asset_hash(repo_root: Path = _REPO_ROOT) -> str:
    entries: list[tuple[str, Path]] = []

    req_path = repo_root / "services/api/requirements.txt"
    if req_path.is_file():
        entries.append((req_path.relative_to(repo_root).as_posix(), req_path))

    api_code_dir = repo_root / "services/api/code"
    if api_code_dir.is_dir():
        for path in api_code_dir.rglob("*"):
            if not path.is_file():
                continue
            rel_to_code = path.relative_to(api_code_dir)
            parts = rel_to_code.parts
            name = path.name
            if (
                "tests" in parts
                or "__pycache__" in parts
                or ".pytest_cache" in parts
                or name.endswith((".pyc", ".pyo"))
                or name.startswith(".")
            ):
                continue
            entries.append((path.relative_to(repo_root).as_posix(), path))

    migrations_dir = repo_root / "services/db/migrations"
    if migrations_dir.is_dir():
        for path in migrations_dir.rglob("*"):
            if not path.is_file():
                continue
            rel_to_migrations = path.relative_to(migrations_dir)
            if "__pycache__" in rel_to_migrations.parts or path.name.startswith("."):
                continue
            entries.append((path.relative_to(repo_root).as_posix(), path))

    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for rel_path, path in entries:
        digest.update(rel_path.encode("utf-8") + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


@jsii.implements(ILocalBundling)
class _LocalApiLambdaBundling:
    def __init__(
        self,
        repo_root: Path = _REPO_ROOT,
        *,
        install_deps: bool | None = None,
    ) -> None:
        self._repo_root = repo_root
        if install_deps is None:
            install_deps = os.environ.get("AIORG_CDK_SKIP_BUNDLING_DEPS", "").strip() != "1"
        self._install_deps = install_deps

    def try_bundle(self, output_dir: str, *, image: Any = None, **kwargs: Any) -> bool:
        try:
            out_path = Path(output_dir)
            out_path.mkdir(parents=True, exist_ok=True)
            if self._install_deps:
                req_src = self._repo_root / "services/api/requirements.txt"
                filtered_lines: list[str] = []
                for line in req_src.read_text(encoding="utf-8").splitlines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith("#") or stripped.startswith("pytest"):
                        continue
                    filtered_lines.append(line)
                tmp_req = tempfile.NamedTemporaryFile(
                    mode="w",
                    suffix=".txt",
                    delete=False,
                    encoding="utf-8",
                )
                tmp_req_path = tmp_req.name
                try:
                    tmp_req.write("\n".join(filtered_lines))
                    if filtered_lines:
                        tmp_req.write("\n")
                    tmp_req.close()
                    subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "pip",
                            "install",
                            "--platform",
                            "manylinux2014_x86_64",
                            "--implementation",
                            "cp",
                            "--python-version",
                            "3.12",
                            "--only-binary=:all:",
                            "--upgrade",
                            "-r",
                            tmp_req_path,
                            "-t",
                            str(out_path),
                            "--quiet",
                        ],
                        check=True,
                    )
                finally:
                    Path(tmp_req_path).unlink(missing_ok=True)

            shutil.copytree(
                self._repo_root / "services/api/code",
                out_path,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(
                    "tests",
                    "__pycache__",
                    ".pytest_cache",
                    "*.pyc",
                    "*.pyo",
                ),
            )
            shutil.copytree(
                self._repo_root / "services/db/migrations",
                out_path / "migrations",
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", ".*"),
            )
            return True
        except Exception:
            return False


def _bundled_api_lambda_code() -> lambda_.Code:
    """Install API Python deps into the Lambda asset (linux/amd64; matches x86_64 Lambdas)."""
    return lambda_.Code.from_asset(
        str(_REPO_ROOT),
        asset_hash=_compute_api_lambda_asset_hash(),
        asset_hash_type=AssetHashType.CUSTOM,
        bundling=BundlingOptions(
            image=lambda_.Runtime.PYTHON_3_12.bundling_image,
            platform="linux/amd64",
            environment={"PIP_CACHE_DIR": "/tmp/pip-cache"},
            local=_LocalApiLambdaBundling(),
            command=[
                "bash",
                "-c",
                "grep -Ev '^pytest|^#|^\\s*$' services/api/requirements.txt "
                "| pip install -r /dev/stdin -t /asset-output && "
                "cp -au services/api/code/. /asset-output/ && "
                "rm -rf /asset-output/tests /asset-output/__pycache__ "
                "/asset-output/.pytest_cache && "
                "mkdir -p /asset-output/migrations && "
                "cp -au services/db/migrations/. /asset-output/migrations/",
            ],
        ),
    )


def _add_bootstrap_live_alias(fn: lambda_.Function) -> lambda_.Alias:
    bootstrap_version = lambda_.Version(
        fn,
        "BootstrapVersion",
        lambda_=fn,
        removal_policy=RemovalPolicy.RETAIN,
    )
    alias = lambda_.Alias(
        fn,
        "Aliaslive",
        alias_name="live",
        version=bootstrap_version,
    )
    alias.node.default_child.cfn_options.update_policy = None
    return alias


def _ensure_website_lambda_asset() -> None:
    """Create a minimal website form proxy asset for offline ``cdk synth``."""
    _LAMBDA_ASSET_DIR.mkdir(parents=True, exist_ok=True)
    handler_path = _LAMBDA_ASSET_DIR / "website_form_proxy.py"
    if not handler_path.exists():
        handler_path.write_text(
            "def handler(event, context):\n"
            '    return {"statusCode": 503, "body": "form proxy not configured"}\n',
            encoding="utf-8",
        )


def _account_id_for_names(stack: Stack) -> str:
    acct = stack.account
    if Token.is_unresolved(acct) or not acct:
        return os.environ.get("AWS_ACCOUNT_ID", "371544405947")
    return acct


def _versioned_spa_bucket_lifecycle() -> list[s3.LifecycleRule]:
    return [
        s3.LifecycleRule(
            noncurrent_version_expiration=Duration.days(30),
            abort_incomplete_multipart_upload_after=Duration.days(7),
        )
    ]


class AIOrgStack(Stack):
    """Production AIOrg serverless topology (see docs/devops_plan.md section 1)."""

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        Tags.of(self).add("Project", "aiorg")

        account_id = _account_id_for_names(self)
        region = self.region
        alert_email = os.environ.get("ALERT_EMAIL", "").strip()

        # ------------------------------------------------------------------
        # S3 buckets
        # ------------------------------------------------------------------
        website_bucket = s3.Bucket(
            self,
            "WebsiteBucket",
            bucket_name=f"aiorg-website-prod-{account_id}",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            versioned=True,
            lifecycle_rules=_versioned_spa_bucket_lifecycle(),
            removal_policy=RemovalPolicy.RETAIN,
        )

        ui_bucket = s3.Bucket(
            self,
            "UiBucket",
            bucket_name=f"aiorg-ui-prod-{account_id}",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            versioned=True,
            lifecycle_rules=_versioned_spa_bucket_lifecycle(),
            removal_policy=RemovalPolicy.RETAIN,
        )

        backoffice_bucket = s3.Bucket(
            self,
            "BackofficeBucket",
            bucket_name=f"aiorg-backoffice-prod-{account_id}",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            versioned=True,
            lifecycle_rules=_versioned_spa_bucket_lifecycle(),
            removal_policy=RemovalPolicy.RETAIN,
        )

        self.blob_bucket = s3.Bucket(
            self,
            "BlobBucket",
            bucket_name=f"aiorg-blobs-prod-{account_id}",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            versioned=False,
            removal_policy=RemovalPolicy.RETAIN,
        )

        logs_bucket = s3.Bucket(
            self,
            "LogsBucket",
            bucket_name=f"aiorg-logs-prod-{account_id}",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.OBJECT_WRITER,
            lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(90))],
            removal_policy=RemovalPolicy.RETAIN,
        )

        # ------------------------------------------------------------------
        # Route 53 + ACM (us-east-1)
        # ------------------------------------------------------------------
        hosted_zone = route53.HostedZone.from_hosted_zone_attributes(
            self,
            "CeptionLabsZone",
            hosted_zone_id="Z0411450L3O9VYZQHN6J",
            zone_name="ceptionlabs.ai",
        )

        aiorg_cert = acm.Certificate(
            self,
            "AiorgCertificate",
            domain_name="aiorg.ceptionlabs.ai",
            subject_alternative_names=[
                "app.aiorg.ceptionlabs.ai",
                "backoffice.aiorg.ceptionlabs.ai",
                "api.aiorg.ceptionlabs.ai",
            ],
            validation=acm.CertificateValidation.from_dns(hosted_zone),
        )

        # ------------------------------------------------------------------
        # CloudFront Function + security headers
        # ------------------------------------------------------------------
        spa_rewrite_fn = cloudfront.Function(
            self,
            "SpaRewriteFunction",
            code=cloudfront.FunctionCode.from_inline(
                """
function handler(event) {
    var request = event.request;
    var uri = request.uri;
    if (!uri.includes('.') && !uri.startsWith('/api/')) {
        request.uri = '/index.html';
    }
    return request;
}
""".strip()
            ),
            runtime=cloudfront.FunctionRuntime.JS_2_0,
        )

        security_headers_policy = cloudfront.ResponseHeadersPolicy(
            self,
            "SecurityHeadersPolicy",
            response_headers_policy_name="aiorg-prod-security-headers",
            security_headers_behavior=cloudfront.ResponseSecurityHeadersBehavior(
                strict_transport_security=cloudfront.ResponseHeadersStrictTransportSecurity(
                    access_control_max_age=Duration.seconds(63072000),
                    include_subdomains=True,
                    preload=True,
                    override=True,
                ),
                content_type_options=cloudfront.ResponseHeadersContentTypeOptions(override=True),
                frame_options=cloudfront.ResponseHeadersFrameOptions(
                    frame_option=cloudfront.HeadersFrameOption.DENY,
                    override=True,
                ),
                referrer_policy=cloudfront.ResponseHeadersReferrerPolicy(
                    referrer_policy=cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN,
                    override=True,
                ),
                xss_protection=cloudfront.ResponseHeadersXSSProtection(
                    protection=True,
                    mode_block=True,
                    override=True,
                ),
            ),
            custom_headers_behavior=cloudfront.ResponseCustomHeadersBehavior(
                custom_headers=[
                    cloudfront.ResponseCustomHeader(
                        header="Permissions-Policy",
                        value=(
                            "accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
                            "magnetometer=(), microphone=(), payment=(), usb=()"
                        ),
                        override=True,
                    )
                ]
            ),
        )

        cf_viewer_fn = [
            cloudfront.FunctionAssociation(
                function=spa_rewrite_fn,
                event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
            )
        ]

        def _spa_distribution(
            dist_id: str,
            bucket: s3.Bucket,
            domain: str,
            log_prefix: str,
            *,
            extra_behaviors: dict[str, cloudfront.BehaviorOptions] | None = None,
        ) -> cloudfront.Distribution:
            dist = cloudfront.Distribution(
                self,
                dist_id,
                default_root_object="index.html",
                domain_names=[domain],
                certificate=aiorg_cert,
                minimum_protocol_version=cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
                http_version=cloudfront.HttpVersion.HTTP2_AND_3,
                default_behavior=cloudfront.BehaviorOptions(
                    origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    compress=True,
                    response_headers_policy=security_headers_policy,
                    function_associations=cf_viewer_fn,
                ),
                additional_behaviors=extra_behaviors or {},
                log_bucket=logs_bucket,
                log_file_prefix=log_prefix,
            )
            route53.ARecord(
                self,
                f"{dist_id}ARecord",
                zone=hosted_zone,
                record_name=domain.replace(".ceptionlabs.ai", ""),
                target=route53.RecordTarget.from_alias(
                    route53_targets.CloudFrontTarget(dist)
                ),
            )
            route53.AaaaRecord(
                self,
                f"{dist_id}AaaaRecord",
                zone=hosted_zone,
                record_name=domain.replace(".ceptionlabs.ai", ""),
                target=route53.RecordTarget.from_alias(
                    route53_targets.CloudFrontTarget(dist)
                ),
            )
            bucket.add_to_resource_policy(
                iam.PolicyStatement(
                    effect=iam.Effect.ALLOW,
                    principals=[iam.ServicePrincipal("cloudfront.amazonaws.com")],
                    actions=["s3:ListBucket"],
                    resources=[bucket.bucket_arn],
                    conditions={
                        "StringEquals": {
                            "AWS:SourceArn": (
                                f"arn:aws:cloudfront::{account_id}:distribution/"
                                f"{dist.distribution_id}"
                            )
                        }
                    },
                )
            )
            return dist

        # ------------------------------------------------------------------
        # Website form proxy Lambda
        # ------------------------------------------------------------------
        _ensure_website_lambda_asset()

        website_form_role = iam.Role(
            self,
            "WebsiteFormLambdaRole",
            role_name="aiorg-website-form-lambda",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        website_form_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )
        website_form_role.add_to_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[
                    f"arn:aws:secretsmanager:{region}:{account_id}:secret:aiorg/prod/*"
                ],
            )
        )

        form_origin_verify = os.environ.get("FORM_REQUEST_ORIGIN_VERIFY", "").strip()

        website_form_lambda = lambda_.Function(
            self,
            "WebsiteFormLambda",
            function_name="aiorg-website-form-lambda",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="website_form_proxy.handler",
            code=lambda_.Code.from_asset(str(_LAMBDA_ASSET_DIR)),
            role=website_form_role,
            timeout=Duration.seconds(15),
            log_retention=logs.RetentionDays.THREE_MONTHS,
            environment={
                "AWS_SECRETS_PREFIX": os.environ.get("AWS_SECRETS_PREFIX", "aiorg/prod"),
                "FORM_REQUEST_API_URL": os.environ.get(
                    "FORM_REQUEST_API_URL", "https://api.aiorg.ceptionlabs.ai"
                ),
                "FORM_REQUEST_CONTEXT_ID": os.environ.get("FORM_REQUEST_CONTEXT_ID", ""),
                "FORM_REQUEST_ORIGIN_VERIFY": form_origin_verify,
            },
        )
        website_form_live = _add_bootstrap_live_alias(website_form_lambda)
        website_form_url = website_form_live.add_function_url(
            auth_type=lambda_.FunctionUrlAuthType.NONE,
        )

        form_origin = origins.FunctionUrlOrigin(
            website_form_url,
            custom_headers=(
                {"X-Aiorg-Origin-Verify": form_origin_verify}
                if form_origin_verify
                else {}
            ),
        )

        website_distribution = _spa_distribution(
            "WebsiteDistribution",
            website_bucket,
            "aiorg.ceptionlabs.ai",
            "website/",
            extra_behaviors={
                "/api/form_request": cloudfront.BehaviorOptions(
                    origin=form_origin,
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                    cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                    origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                    response_headers_policy=security_headers_policy,
                ),
            },
        )
        ui_distribution = _spa_distribution(
            "UiDistribution",
            ui_bucket,
            "app.aiorg.ceptionlabs.ai",
            "ui/",
        )
        backoffice_distribution = _spa_distribution(
            "BackofficeDistribution",
            backoffice_bucket,
            "backoffice.aiorg.ceptionlabs.ai",
            "backoffice/",
        )

        # ------------------------------------------------------------------
        # VPC + Aurora
        # ------------------------------------------------------------------
        self.vpc = ec2.Vpc(
            self,
            "DatabaseVpc",
            max_azs=2,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="isolated",
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED,
                    cidr_mask=24,
                )
            ],
        )

        self.db_cluster = rds.DatabaseCluster(
            self,
            "AuroraCluster",
            engine=rds.DatabaseClusterEngine.aurora_postgres(
                version=rds.AuroraPostgresEngineVersion.of("17.4", "17")
            ),
            default_database_name="aiorg",
            credentials=rds.Credentials.from_generated_secret("aiorg_admin"),
            writer=rds.ClusterInstance.serverless_v2("writer"),
            serverless_v2_min_capacity=0,
            serverless_v2_max_capacity=2,
            serverless_v2_auto_pause_duration=Duration.minutes(5),
            enable_data_api=True,
            storage_encrypted=True,
            deletion_protection=True,
            backup=rds.BackupProps(retention=Duration.days(7)),
            vpc=self.vpc,
            vpc_subnets=ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_ISOLATED
            ),
            removal_policy=RemovalPolicy.SNAPSHOT,
        )

        db_secret_arn = (
            self.db_cluster.secret.secret_arn
            if self.db_cluster.secret is not None
            else f"arn:aws:secretsmanager:{region}:{account_id}:secret:*"
        )

        # ------------------------------------------------------------------
        # SQS
        # ------------------------------------------------------------------
        self.run_dlq = sqs.Queue(
            self,
            "AgentRunsDlq",
            retention_period=Duration.days(14),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
        )

        self.run_queue = sqs.Queue(
            self,
            "AgentRunsQueue",
            visibility_timeout=Duration.minutes(16),
            retention_period=Duration.days(4),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=3,
                queue=self.run_dlq,
            ),
        )

        # ------------------------------------------------------------------
        # Runtime IAM helpers
        # ------------------------------------------------------------------
        bedrock_resources = [
            f"arn:aws:bedrock:{region}::foundation-model/*",
            "arn:aws:bedrock:*::foundation-model/*",
            f"arn:aws:bedrock:{region}:{account_id}:inference-profile/us.anthropic.claude-sonnet-4-6",
            f"arn:aws:bedrock:{region}:{account_id}:inference-profile/us.anthropic.claude-opus-4-6",
            f"arn:aws:bedrock:{region}:{account_id}:inference-profile/us.anthropic.claude-opus-4-6-v1",
        ]

        def _data_api_statement() -> iam.PolicyStatement:
            return iam.PolicyStatement(
                actions=[
                    "rds-data:ExecuteStatement",
                    "rds-data:BatchExecuteStatement",
                    "rds-data:BeginTransaction",
                    "rds-data:CommitTransaction",
                    "rds-data:RollbackTransaction",
                ],
                resources=[self.db_cluster.cluster_arn, db_secret_arn],
            )

        def _secrets_statement(*, write: bool = False) -> iam.PolicyStatement:
            actions = ["secretsmanager:GetSecretValue"]
            if write:
                actions.extend(
                    [
                        "secretsmanager:CreateSecret",
                        "secretsmanager:PutSecretValue",
                        "secretsmanager:DeleteSecret",
                    ]
                )
            return iam.PolicyStatement(
                actions=actions,
                resources=[
                    f"arn:aws:secretsmanager:{region}:{account_id}:secret:aiorg/prod/*",
                    db_secret_arn,
                ],
            )

        def _blob_statement() -> iam.PolicyStatement:
            return iam.PolicyStatement(
                actions=[
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:ListBucket",
                ],
                resources=[
                    self.blob_bucket.bucket_arn,
                    f"{self.blob_bucket.bucket_arn}/*",
                ],
            )

        def _bedrock_statement() -> iam.PolicyStatement:
            return iam.PolicyStatement(
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                ],
                resources=bedrock_resources,
            )

        api_role = iam.Role(
            self,
            "ApiLambdaRole",
            role_name="aiorg-api-lambda",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        api_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )
        api_role.add_to_policy(_data_api_statement())
        api_role.add_to_policy(_secrets_statement(write=True))
        api_role.add_to_policy(_blob_statement())
        api_role.add_to_policy(_bedrock_statement())
        api_role.add_to_policy(
            iam.PolicyStatement(
                actions=["sqs:SendMessage"],
                resources=[self.run_queue.queue_arn],
            )
        )
        api_role.add_to_policy(
            iam.PolicyStatement(
                actions=["ce:GetCostAndUsage", "budgets:ViewBudget"],
                resources=["*"],
            )
        )

        worker_role = iam.Role(
            self,
            "WorkerLambdaRole",
            role_name="aiorg-worker-lambda",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        )
        worker_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )
        worker_role.add_to_policy(_data_api_statement())
        worker_role.add_to_policy(_secrets_statement(write=True))
        worker_role.add_to_policy(_blob_statement())
        worker_role.add_to_policy(_bedrock_statement())
        worker_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueAttributes",
                    "sqs:SendMessage",
                ],
                resources=[self.run_queue.queue_arn, self.run_dlq.queue_arn],
            )
        )

        api_code = _bundled_api_lambda_code()

        common_lambda_env = {
            "APP_ENV": "prod",
            "AUTH_MODE": "auth0",
            "BACKOFFICE_AUTH_MODE": "auth0",
            "SECRET_BACKEND": "aws_secrets_manager",
            "AWS_SECRETS_PREFIX": os.environ.get("AWS_SECRETS_PREFIX", "aiorg/prod"),
            "LLM_BACKEND": "bedrock",
            "LANGFUSE_HOST": os.environ.get(
                "LANGFUSE_HOST", "https://us.cloud.langfuse.com"
            ),
            "ALLOW_UNSIGNED_WEBHOOKS": "0",
            "PUBLIC_API_BASE_URL": os.environ.get(
                "PUBLIC_API_BASE_URL", "https://api.aiorg.ceptionlabs.ai"
            ),
            "PUBLIC_UI_BASE_URL": os.environ.get(
                "PUBLIC_UI_BASE_URL", "https://app.aiorg.ceptionlabs.ai"
            ),
            "BACKOFFICE_STAFF_ALLOWLIST": os.environ.get(
                "BACKOFFICE_STAFF_ALLOWLIST", "brooks@ceptionlabs.ai"
            ),
            "AUTH0_DOMAIN": _env_or_prod_default("AUTH0_DOMAIN"),
            "AUTH0_AUDIENCE": _env_or_prod_default(
                "AUTH0_AUDIENCE", "https://api.aiorg.ceptionlabs.ai"
            ),
            "AUTH0_CLIENT_ID": _env_or_prod_default("AUTH0_CLIENT_ID"),
            "BACKOFFICE_AUTH0_DOMAIN": _env_or_prod_default("BACKOFFICE_AUTH0_DOMAIN"),
            "BACKOFFICE_AUTH0_AUDIENCE": _env_or_prod_default(
                "BACKOFFICE_AUTH0_AUDIENCE", "aiorg-backoffice"
            ),
            "BACKOFFICE_AUTH0_CLIENT_ID": _env_or_prod_default(
                "BACKOFFICE_AUTH0_CLIENT_ID"
            ),
            "DB_CLUSTER_ARN": self.db_cluster.cluster_arn,
            "DB_SECRET_ARN": db_secret_arn,
            "S3_BUCKET": self.blob_bucket.bucket_name,
            "AGENT_RUNS_QUEUE_URL": self.run_queue.queue_url,
        }

        api_lambda = lambda_.Function(
            self,
            "ApiLambda",
            function_name="aiorg-api-lambda",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="lambda_handlers.api_handler",
            code=api_code,
            role=api_role,
            timeout=Duration.seconds(60),
            memory_size=512,
            log_retention=logs.RetentionDays.THREE_MONTHS,
            environment=common_lambda_env,
        )
        api_live = _add_bootstrap_live_alias(api_lambda)

        worker_lambda = lambda_.Function(
            self,
            "WorkerLambda",
            function_name="aiorg-worker-lambda",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="lambda_handlers.worker_handler",
            code=api_code,
            role=worker_role,
            timeout=Duration.minutes(15),
            memory_size=1024,
            log_retention=logs.RetentionDays.THREE_MONTHS,
            environment=common_lambda_env,
        )
        worker_live = _add_bootstrap_live_alias(worker_lambda)
        worker_live.add_event_source(
            lambda_event_sources.SqsEventSource(
                self.run_queue,
                batch_size=1,
                max_concurrency=5,
                report_batch_item_failures=True,
            )
        )

        dispatcher_lambda = lambda_.Function(
            self,
            "DispatcherLambda",
            function_name="aiorg-dispatcher-lambda",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="lambda_handlers.dispatcher_handler",
            code=api_code,
            role=worker_role,
            timeout=Duration.minutes(1),
            log_retention=logs.RetentionDays.THREE_MONTHS,
            environment=common_lambda_env,
        )
        dispatcher_live = _add_bootstrap_live_alias(dispatcher_lambda)

        migrate_lambda = lambda_.Function(
            self,
            "MigrateLambda",
            function_name="aiorg-migrate-lambda",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="lambda_handlers.migrate_handler",
            code=api_code,
            role=api_role,
            timeout=Duration.minutes(5),
            log_retention=logs.RetentionDays.THREE_MONTHS,
            environment=common_lambda_env,
        )
        migrate_live = _add_bootstrap_live_alias(migrate_lambda)

        scheduler_role = iam.Role(
            self,
            "SchedulerRole",
            role_name="aiorg-scheduler",
            assumed_by=iam.ServicePrincipal("events.amazonaws.com"),
        )
        scheduler_role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[dispatcher_live.function_arn],
            )
        )

        dispatcher_rule = events.Rule(
            self,
            "DispatcherScheduleRule",
            schedule=events.Schedule.rate(Duration.minutes(1)),
        )
        dispatcher_rule.add_target(event_targets.LambdaFunction(dispatcher_live))

        # ------------------------------------------------------------------
        # SNS + security audit logs
        # ------------------------------------------------------------------
        alerts_topic = sns.Topic(self, "ProdAlertsTopic", topic_name="aiorg-prod-alerts")
        if alert_email:
            alerts_topic.add_subscription(sns_subs.EmailSubscription(alert_email))

        security_audit_log_group = logs.LogGroup(
            self,
            "SecurityAuditLogGroup",
            log_group_name="aiorg-prod-security-audit",
            retention=logs.RetentionDays.ONE_YEAR,
            removal_policy=RemovalPolicy.RETAIN,
        )

        api_access_log_group = logs.LogGroup(
            self,
            "ApiAccessLogGroup",
            log_group_name="aiorg-prod-api-access-logs",
            retention=logs.RetentionDays.THREE_MONTHS,
            removal_policy=RemovalPolicy.RETAIN,
        )

        sns_action = cw_actions.SnsAction(alerts_topic)
        not_breaching = cloudwatch.TreatMissingData.NOT_BREACHING

        # Alarms (section 8.2)
        dlq_alarm = cloudwatch.Alarm(
            self,
            "DlqDepthAlarm",
            metric=self.run_dlq.metric_approximate_number_of_messages_visible(),
            threshold=0,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=not_breaching,
            alarm_description="AgentRunsDlq has visible messages",
        )
        dlq_alarm.add_alarm_action(sns_action)
        dlq_alarm.add_ok_action(sns_action)

        queue_age_alarm = cloudwatch.Alarm(
            self,
            "QueueAgeAlarm",
            metric=self.run_queue.metric_approximate_age_of_oldest_message(),
            threshold=600,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=not_breaching,
            alarm_description="AgentRunsQueue oldest message age > 10 minutes",
        )
        queue_age_alarm.add_alarm_action(sns_action)
        queue_age_alarm.add_ok_action(sns_action)

        api_errors_alarm = cloudwatch.Alarm(
            self,
            "ApiLambdaErrorsAlarm",
            metric=api_lambda.metric_errors(period=Duration.minutes(5), statistic="sum"),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=not_breaching,
        )
        api_errors_alarm.add_alarm_action(sns_action)
        api_errors_alarm.add_ok_action(sns_action)

        worker_errors_alarm = cloudwatch.Alarm(
            self,
            "WorkerLambdaErrorsAlarm",
            metric=worker_lambda.metric_errors(
                period=Duration.minutes(5), statistic="sum"
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=not_breaching,
        )
        worker_errors_alarm.add_alarm_action(sns_action)
        worker_errors_alarm.add_ok_action(sns_action)

        api_throttles_alarm = cloudwatch.Alarm(
            self,
            "ApiLambdaThrottlesAlarm",
            metric=api_lambda.metric_throttles(
                period=Duration.minutes(5), statistic="sum"
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=not_breaching,
        )
        api_throttles_alarm.add_alarm_action(sns_action)
        api_throttles_alarm.add_ok_action(sns_action)

        worker_throttles_alarm = cloudwatch.Alarm(
            self,
            "WorkerLambdaThrottlesAlarm",
            metric=worker_lambda.metric_throttles(
                period=Duration.minutes(5), statistic="sum"
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=not_breaching,
        )
        worker_throttles_alarm.add_alarm_action(sns_action)
        worker_throttles_alarm.add_ok_action(sns_action)

        migrate_errors_alarm = cloudwatch.Alarm(
            self,
            "MigrateLambdaErrorsAlarm",
            metric=migrate_lambda.metric_errors(
                period=Duration.minutes(5), statistic="sum"
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=not_breaching,
        )
        migrate_errors_alarm.add_alarm_action(sns_action)
        migrate_errors_alarm.add_ok_action(sns_action)

        aurora_capacity_alarm = cloudwatch.Alarm(
            self,
            "AuroraMaxCapacityAlarm",
            metric=cloudwatch.Metric(
                namespace="AWS/RDS",
                metric_name="ServerlessDatabaseCapacity",
                dimensions_map={
                    "DBClusterIdentifier": self.db_cluster.cluster_identifier
                },
                statistic="Maximum",
                period=Duration.minutes(5),
            ),
            threshold=2,
            evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=not_breaching,
            alarm_description="Aurora at max ACU (2) for 15 minutes",
        )
        aurora_capacity_alarm.add_alarm_action(sns_action)
        aurora_capacity_alarm.add_ok_action(sns_action)

        def _cf_5xx_alarm(dist: cloudfront.Distribution, label: str) -> cloudwatch.Alarm:
            alarm = cloudwatch.Alarm(
                self,
                f"CloudFront5xx{label}Alarm",
                metric=cloudwatch.Metric(
                    namespace="AWS/CloudFront",
                    metric_name="5xxErrorRate",
                    dimensions_map={
                        "DistributionId": dist.distribution_id,
                        "Region": "Global",
                    },
                    statistic="Average",
                    period=Duration.minutes(5),
                ),
                threshold=1,
                evaluation_periods=2,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                treat_missing_data=not_breaching,
            )
            alarm.add_alarm_action(sns_action)
            alarm.add_ok_action(sns_action)
            return alarm

        _cf_5xx_alarm(website_distribution, "Website")
        _cf_5xx_alarm(ui_distribution, "Ui")
        _cf_5xx_alarm(backoffice_distribution, "Backoffice")

        # CodeDeploy
        codedeploy_app = codedeploy.LambdaApplication(
            self, "LambdaCodeDeployApp", application_name="aiorg-prod-lambdas"
        )

        api_deployment_group = codedeploy.LambdaDeploymentGroup(
            self,
            "ApiLambdaDeploymentGroup",
            application=codedeploy_app,
            deployment_group_name="aiorg-api-lambda-live",
            alias=api_live,
            deployment_config=codedeploy.LambdaDeploymentConfig.LINEAR_10_PERCENT_EVERY_1_MINUTE,
            alarms=[api_errors_alarm],
            auto_rollback=codedeploy.AutoRollbackConfig(
                deployment_in_alarm=True,
                failed_deployment=True,
                stopped_deployment=True,
            ),
        )

        worker_deployment_group = codedeploy.LambdaDeploymentGroup(
            self,
            "WorkerLambdaDeploymentGroup",
            application=codedeploy_app,
            deployment_group_name="aiorg-worker-lambda-live",
            alias=worker_live,
            deployment_config=codedeploy.LambdaDeploymentConfig.LINEAR_10_PERCENT_EVERY_1_MINUTE,
            alarms=[worker_errors_alarm],
            auto_rollback=codedeploy.AutoRollbackConfig(
                deployment_in_alarm=True,
                failed_deployment=True,
                stopped_deployment=True,
            ),
        )

        # deploy.sh shifts :live via CodeDeploy; cdk deploy must not run alias shifts.
        for live_alias in (api_live, worker_live):
            live_alias.node.default_child.cfn_options.update_policy = None

        # ------------------------------------------------------------------
        # API Gateway HTTP API
        # ------------------------------------------------------------------
        http_api = apigwv2.CfnApi(
            self,
            "ApiGatewayHttpApi",
            name="aiorg-prod-api",
            protocol_type="HTTP",
        )

        api_integration = apigwv2.CfnIntegration(
            self,
            "ApiLambdaIntegration",
            api_id=http_api.ref,
            integration_type="AWS_PROXY",
            integration_uri=api_live.function_arn,
            payload_format_version="2.0",
        )

        apigwv2.CfnRoute(
            self,
            "ApiDefaultRoute",
            api_id=http_api.ref,
            route_key="ANY /{proxy+}",
            target=f"integrations/{api_integration.ref}",
        )
        apigwv2.CfnRoute(
            self,
            "ApiRootRoute",
            api_id=http_api.ref,
            route_key="ANY /",
            target=f"integrations/{api_integration.ref}",
        )

        public_route_keys = [
            "POST /v1/embed/sessions",
            "POST /v1/embed/sessions/{session_id}/complete",
            "POST /v1/webhooks/tavus",
            "POST /v1/webhooks/stripe",
        ]
        for key in public_route_keys:
            apigwv2.CfnRoute(
                self,
                f"ApiRoute{key.replace(' ', '').replace('/', '').replace('{', '').replace('}', '')}",
                api_id=http_api.ref,
                route_key=key,
                target=f"integrations/{api_integration.ref}",
            )

        stage = apigwv2.CfnStage(
            self,
            "ApiDefaultStage",
            api_id=http_api.ref,
            stage_name="$default",
            auto_deploy=True,
            access_log_settings=apigwv2.CfnStage.AccessLogSettingsProperty(
                destination_arn=api_access_log_group.log_group_arn,
                format=(
                    '{"requestId":"$context.requestId","ip":"$context.identity.sourceIp",'
                    '"requestTime":"$context.requestTime","httpMethod":"$context.httpMethod",'
                    '"routeKey":"$context.routeKey","status":"$context.status",'
                    '"protocol":"$context.protocol","responseLength":"$context.responseLength"}'
                ),
            ),
            default_route_settings=apigwv2.CfnStage.RouteSettingsProperty(
                throttling_burst_limit=100,
                throttling_rate_limit=50,
            ),
        )

        api_domain = apigwv2.CfnDomainName(
            self,
            "ApiCustomDomain",
            domain_name="api.aiorg.ceptionlabs.ai",
            domain_name_configurations=[
                apigwv2.CfnDomainName.DomainNameConfigurationProperty(
                    certificate_arn=aiorg_cert.certificate_arn,
                    endpoint_type="REGIONAL",
                    security_policy="TLS_1_2",
                )
            ],
        )
        apigwv2.CfnApiMapping(
            self,
            "ApiDomainMapping",
            api_id=http_api.ref,
            domain_name=api_domain.ref,
            stage=stage.ref,
        )

        route53.ARecord(
            self,
            "ApiDomainARecord",
            zone=hosted_zone,
            record_name="api.aiorg",
            target=route53.RecordTarget.from_alias(
                route53_targets.ApiGatewayv2DomainProperties(
                    regional_domain_name=api_domain.attr_regional_domain_name,
                    regional_hosted_zone_id=api_domain.attr_regional_hosted_zone_id,
                )
            ),
        )
        route53.AaaaRecord(
            self,
            "ApiDomainAaaaRecord",
            zone=hosted_zone,
            record_name="api.aiorg",
            target=route53.RecordTarget.from_alias(
                route53_targets.ApiGatewayv2DomainProperties(
                    regional_domain_name=api_domain.attr_regional_domain_name,
                    regional_hosted_zone_id=api_domain.attr_regional_hosted_zone_id,
                )
            ),
        )

        lambda_.CfnPermission(
            self,
            "ApiGatewayInvokeApiLambdaLive",
            action="lambda:InvokeFunction",
            function_name=api_live.function_arn,
            principal="apigateway.amazonaws.com",
            source_arn=f"arn:aws:execute-api:{region}:{account_id}:{http_api.ref}/*",
        )

        api_5xx_alarm = cloudwatch.Alarm(
            self,
            "ApiGateway5xxAlarm",
            metric=cloudwatch.Metric(
                namespace="AWS/ApiGateway",
                metric_name="5xx",
                dimensions_map={"ApiId": http_api.ref},
                statistic="Sum",
                period=Duration.minutes(5),
            ),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=not_breaching,
        )
        api_5xx_alarm.add_alarm_action(sns_action)
        api_5xx_alarm.add_ok_action(sns_action)

        api_latency_alarm = cloudwatch.Alarm(
            self,
            "ApiLatencyP99Alarm",
            metric=cloudwatch.Metric(
                namespace="AWS/ApiGateway",
                metric_name="Latency",
                dimensions_map={"ApiId": http_api.ref},
                statistic="p99",
                period=Duration.minutes(5),
            ),
            threshold=5000,
            evaluation_periods=2,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=not_breaching,
        )
        api_latency_alarm.add_alarm_action(sns_action)
        api_latency_alarm.add_ok_action(sns_action)

        # ------------------------------------------------------------------
        # Dashboard + budget + anomaly monitor
        # ------------------------------------------------------------------
        cloudwatch.Dashboard(
            self,
            "ProdDashboard",
            dashboard_name="aiorg-prod",
            widgets=[
                [
                    cloudwatch.GraphWidget(
                        title="API Gateway 5xx",
                        left=[api_5xx_alarm.metric],
                        width=12,
                    ),
                    cloudwatch.GraphWidget(
                        title="Lambda errors",
                        left=[
                            api_lambda.metric_errors(),
                            worker_lambda.metric_errors(),
                        ],
                        width=12,
                    ),
                ],
                [
                    cloudwatch.GraphWidget(
                        title="SQS depth",
                        left=[
                            self.run_queue.metric_approximate_number_of_messages_visible(),
                            self.run_dlq.metric_approximate_number_of_messages_visible(),
                        ],
                        width=12,
                    ),
                    cloudwatch.GraphWidget(
                        title="Aurora ACU",
                        left=[aurora_capacity_alarm.metric],
                        width=12,
                    ),
                ],
            ],
        )

        budgets.CfnBudget(
            self,
            "MonthlyBudget",
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name="aiorg-prod-monthly",
                budget_limit=budgets.CfnBudget.SpendProperty(amount=50, unit="USD"),
                budget_type="COST",
                cost_filters={"TagKeyValue": ["Project$aiorg"]},
                time_unit="MONTHLY",
            ),
            notifications_with_subscribers=[
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        comparison_operator="GREATER_THAN",
                        notification_type="ACTUAL",
                        threshold=50,
                    ),
                    subscribers=[
                        budgets.CfnBudget.SubscriberProperty(
                            address=alerts_topic.topic_arn,
                            subscription_type="SNS",
                        )
                    ],
                ),
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        comparison_operator="GREATER_THAN",
                        notification_type="ACTUAL",
                        threshold=80,
                    ),
                    subscribers=[
                        budgets.CfnBudget.SubscriberProperty(
                            address=alerts_topic.topic_arn,
                            subscription_type="SNS",
                        )
                    ],
                ),
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        comparison_operator="GREATER_THAN",
                        notification_type="ACTUAL",
                        threshold=100,
                    ),
                    subscribers=[
                        budgets.CfnBudget.SubscriberProperty(
                            address=alerts_topic.topic_arn,
                            subscription_type="SNS",
                        )
                    ],
                ),
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        comparison_operator="GREATER_THAN",
                        notification_type="FORECASTED",
                        threshold=100,
                    ),
                    subscribers=[
                        budgets.CfnBudget.SubscriberProperty(
                            address=alerts_topic.topic_arn,
                            subscription_type="SNS",
                        )
                    ],
                ),
            ],
        )

        # Linked/member accounts cannot create CUSTOM (tag) monitors; SERVICE is allowed.
        ce.CfnAnomalyMonitor(
            self,
            "CostAnomalyMonitor",
            monitor_name="aiorg-prod-aws-services",
            monitor_type="DIMENSIONAL",
            monitor_dimension="SERVICE",
        )

        # ------------------------------------------------------------------
        # Outputs
        # ------------------------------------------------------------------
        CfnOutput(self, "BlobBucketName", value=self.blob_bucket.bucket_name)
        CfnOutput(self, "WebsiteBucketName", value=website_bucket.bucket_name)
        CfnOutput(self, "UiBucketName", value=ui_bucket.bucket_name)
        CfnOutput(self, "BackofficeBucketName", value=backoffice_bucket.bucket_name)
        CfnOutput(
            self,
            "WebsiteUrl",
            value="https://aiorg.ceptionlabs.ai",
        )
        CfnOutput(self, "DbClusterArn", value=self.db_cluster.cluster_arn)
        if self.db_cluster.secret is not None:
            CfnOutput(self, "DbSecretArn", value=self.db_cluster.secret.secret_arn)
        CfnOutput(self, "AgentRunsQueueUrl", value=self.run_queue.queue_url)
        CfnOutput(self, "ApiEndpoint", value="https://api.aiorg.ceptionlabs.ai")
        CfnOutput(self, "AlertsTopicArn", value=alerts_topic.topic_arn)
        CfnOutput(
            self, "SecurityAuditLogGroupName", value=security_audit_log_group.log_group_name
        )