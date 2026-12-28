# ISMS scope

Last updated: 2026-12-28.

## In scope

AIOrg **production** workloads in AWS account **371544405947**, region **us-east-1**:

| Boundary | Description |
|---|---|
| Public hosts | `https://aiorg.ceptionlabs.ai`, `https://app.aiorg.ceptionlabs.ai`, `https://backoffice.aiorg.ceptionlabs.ai`, `https://api.aiorg.ceptionlabs.ai` |
| IaC / stack | `AIOrgProdStack` in `devops/prod/cdk` (tag `Project=aiorg`) |
| Source & CI | GitHub repository `brooks-adcock/AIOrg`, OIDC deploy roles, branch protection on `main` |
| Identity | Auth0 tenant used for customer and backoffice auth |
| Observability / LLM ops | Langfuse Cloud US (`https://us.cloud.langfuse.com`) |
| Media / realtime | Tavus (webhooks and API) |
| Billing | Stripe (Checkout, Portal, webhooks) |
| Secrets (human) | Dashlane as source of truth; runtime copies in AWS Secrets Manager `aiorg/prod/*` |

## Coexistence boundaries (shared account)

The same AWS account hosts Ception Labs marketing infrastructure (`ceptionlabs.ai` apex site, existing buckets/distributions). Those resources are **out of scope** for AIOrg change management except where AIOrg shares:

- The Route 53 hosted zone `ceptionlabs.ai` (DNS records for AIOrg subdomains only).
- Account-level CloudTrail (one multi-region trail for the account).
- GitHub OIDC provider and shared SSO access patterns.

AIOrg automation must not modify Ception Labs application resources. Provisioner/deployer IAM boundaries enforce `Project=aiorg` tagging.

## Out of scope

- HIPAA-regulated workloads (explicitly excluded).
- Paid WAF, paid SIEM, or paid third-party certification audits in the day-0 cut.
- Local developer machines except as generic endpoint hygiene (not audited as production).