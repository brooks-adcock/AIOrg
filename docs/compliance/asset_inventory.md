# Asset inventory

Last updated: 2026-12-28. Owner: Ception Labs engineering (Brooks Adcock).

## AWS (account 371544405947, us-east-1, `Project=aiorg`)

| Asset class | Identifier / name | Purpose | Data classification |
|---|---|---|---|
| Network | `DatabaseVpc` (isolated Aurora VPC, 0 NAT) | Aurora PostgreSQL 17 Serverless v2 | Infrastructure |
| Database | Aurora cluster (AIOrg prod) | Tenant graph, CRM, billing, audit metadata | Customer confidential |
| API edge | API Gateway HTTP API + custom domain `api.aiorg.ceptionlabs.ai` | Control plane REST/MCP/OAuth | Customer confidential |
| Compute | `aiorg-api-lambda` (`:live`) | FastAPI via Mangum | Customer confidential |
| Compute | `aiorg-worker-lambda` (`:live`) | SQS agent runs | Customer confidential |
| Compute | `aiorg-dispatcher-lambda` (`:live`) | Due-run dispatch | Customer confidential |
| Compute | `aiorg-migrate-lambda` (`:live`) | Forward SQL migrations (Data API) | Infrastructure |
| Compute | `aiorg-website-form-lambda` (`:live`) | Website `/api/form_request` proxy | Limited customer content |
| Queue | Agent runs queue + DLQ | Async agent execution | Operational |
| Object storage | `aiorg-website-prod-371544405947` | Marketing SPA | Public |
| Object storage | `aiorg-ui-prod-371544405947` | App SPA | Public |
| Object storage | `aiorg-backoffice-prod-371544405947` | Backoffice SPA | Restricted (staff UI) |
| Object storage | `aiorg-blobs-prod-371544405947` | Content-addressed blobs | Customer confidential |
| Object storage | `aiorg-logs-prod-371544405947` | CloudFront access logs | Operational |
| Secrets | Secrets Manager `aiorg/prod/*` | Runtime and connector secrets | Credentials |
| Logging | CloudWatch log groups (90-day app logs) | Request and function logs | Operational |
| Logging | `aiorg-prod-security-audit` (365-day) | Structured security audit JSON | Security / compliance |
| IAM (human/CI) | `aiorg-provisioning-supervisor`, `aiorg-provisioner`, `aiorg-deployer` | Bootstrap vs CDK vs rollout | Credentials |
| IAM (runtime) | `aiorg-api-lambda`, `aiorg-worker-lambda`, `aiorg-scheduler`, `aiorg-website-form-lambda` roles | Least-privilege data plane | Credentials |
| DNS/TLS | Route 53 records + ACM cert (four AIOrg hosts) | Public endpoints | Infrastructure |
| CDN | Three CloudFront distributions (website, UI, backoffice) | Static hosting + security headers | Public |
| Alerting | SNS `aiorg-prod-alerts`, CloudWatch alarms, $50 `Project=aiorg` budget | Incident signal | Operational |

## External services

| Asset | Identifier | Purpose |
|---|---|---|
| GitHub | `brooks-adcock/AIOrg` | Source, PR checks, OIDC deploy |
| Auth0 | Prod tenant / Organizations | Customer and backoffice authentication |
| Langfuse Cloud | US project (`LANGFUSE_HOST`) | Traces, prompts (when wired) |
| Tavus | API + webhooks | SDR embed video |
| Stripe | Billing account (test/live per env config) | Subscriptions and metering |
| Dashlane | Team vault | Human secret source |

## Documentation

| Asset | Location |
|---|---|
| Architecture & devops plan | `docs/devops_plan.md`, `docs/architecture/` |
| ISMS records | `docs/compliance/` |
| Settled decisions | `docs/decisions.md` |