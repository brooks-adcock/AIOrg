from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_ec2 as ec2,
    aws_rds as rds,
    aws_s3 as s3,
    aws_sqs as sqs,
)
from constructs import Construct


class AIOrgStack(Stack):
    """Core AWS serverless foundation for AIOrg.

    Provisions:
      - Private S3 bucket for content-addressed context blobs
      - Private S3 bucket + CloudFront distribution (OAC) for the React/Vite SPA
      - Isolated VPC (0 NAT gateways) + Aurora PostgreSQL 17 Serverless v2
        (MinCapacity=0 ACUs auto-pause, RDS Data API enabled)
      - SQS run queue + DLQ for DAG agent & Python connector workers

    API Gateway + Lambda functions (API, Worker/Connector) attach to these
    resources once application code exists under services/api/code and
    services/worker/code.
    """

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # ------------------------------------------------------------------
        # 1. Content-Addressed Context Blob Bucket
        # ------------------------------------------------------------------
        self.blob_bucket = s3.Bucket(
            self,
            "BlobBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            versioned=False,  # Blobs are immutable & content-addressed by sha256
            removal_policy=RemovalPolicy.RETAIN,
        )

        # ------------------------------------------------------------------
        # 2. Static React/Vite SPA Hosting (S3 + CloudFront OAC)
        # ------------------------------------------------------------------
        self.ui_bucket = s3.Bucket(
            self,
            "UiBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        self.ui_distribution = cloudfront.Distribution(
            self,
            "UiDistribution",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(self.ui_bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                compress=True,
            ),
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=403,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.seconds(0),
                ),
                cloudfront.ErrorResponse(
                    http_status=404,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.seconds(0),
                ),
            ],
        )

        # ------------------------------------------------------------------
        # 3. Database: Zero-NAT Isolated VPC + Aurora PG 17 Serverless v2
        # ------------------------------------------------------------------
        # Lambdas connect via HTTPS RDS Data API during POC, avoiding ~$32/mo
        # NAT Gateway charges while keeping direct outbound access to LLM APIs.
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
            vpc=self.vpc,
            vpc_subnets=ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_ISOLATED
            ),
            removal_policy=RemovalPolicy.SNAPSHOT,
        )

        # ------------------------------------------------------------------
        # 4. Async DAG Run Queue (SQS + DLQ)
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
            # Match max Lambda worker timeout (15 min) + small buffer
            visibility_timeout=Duration.minutes(16),
            retention_period=Duration.days(4),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=3,
                queue=self.run_dlq,
            ),
        )

        # ------------------------------------------------------------------
        # Outputs
        # ------------------------------------------------------------------
        CfnOutput(self, "BlobBucketName", value=self.blob_bucket.bucket_name)
        CfnOutput(self, "UiBucketName", value=self.ui_bucket.bucket_name)
        CfnOutput(
            self,
            "UiUrl",
            value=f"https://{self.ui_distribution.distribution_domain_name}",
        )
        CfnOutput(self, "DbClusterArn", value=self.db_cluster.cluster_arn)
        if self.db_cluster.secret is not None:
            CfnOutput(self, "DbSecretArn", value=self.db_cluster.secret.secret_arn)
        CfnOutput(self, "AgentRunsQueueUrl", value=self.run_queue.queue_url)
