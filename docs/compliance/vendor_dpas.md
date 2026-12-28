# Vendor DPA / terms records

Last updated: 2026-12-28. **Do not treat this file as a signed DPA.** Record what was verified and when.

## Subprocessors

| Vendor | Role | Region / residency | Terms / DPA URL (verify live) | Date checked | Notes |
|---|---|---|---|---|---|
| AWS | Hosting (Lambda, Aurora, S3, CloudFront, API Gateway, Secrets Manager, CloudWatch) | `us-east-1` (AIOrg stack); CloudTrail account-wide | https://aws.amazon.com/compliance/data-privacy/ | 2026-12-28 | Aurora PITR retention **7 days** — deleted rows restorable only within that window |
| Auth0 | Authentication, Organizations, Enterprise SSO | Auth0 cloud (US tenant configuration) | https://auth0.com/legal | 2026-12-28 | Management API credentials in Secrets Manager |
| Langfuse Cloud | LLM traces / prompts (US) | **US** — `https://us.cloud.langfuse.com` (not EU `cloud.langfuse.com`) | https://langfuse.com/terms | 2026-12-28 | Hobby plan data access ~30 days; align purge with tenant offboarding |
| Tavus | Video SDR embed | Vendor US API | https://www.tavus.io/legal | 2026-12-28 | Webhooks to `api.aiorg.ceptionlabs.ai` |
| Stripe | Billing, Checkout, Portal | Stripe infrastructure | https://stripe.com/legal | 2026-12-28 | Webhook HMAC via `STRIPE_WEBHOOK_SECRET` |
| GitHub | Source repository, Actions OIDC | GitHub cloud | https://docs.github.com/en/site-policy/github-terms | 2026-12-28 | No long-lived AWS keys in workflows |
| Dashlane | Human secret vault (source of truth) | Dashlane cloud | https://www.dashlane.com/legal | 2026-12-28 | **Not used in GitHub Actions**; SSO sync to Secrets Manager only |

## Privacy retention note (Aurora PITR)

Logical deletes (tenant purge, user deletion when implemented) remain recoverable via Aurora PITR until the **7-day** backup window expires. After expiry, those rows are **not** restorable from PITR. Document this in customer-facing privacy material when published.