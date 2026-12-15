---
key: meridian-freight-eval-debrief-2026-12-15
title: "Meridian Freight Systems — Mid-Evaluation Sandbox Debrief"
change_summary: "Zoom transcript: Meridian Freight Systems mid-evaluation sandbox debrief"
properties:
  source: "zoom"
  call_type: "prospect_evaluation"
  account: "Meridian Freight Systems"
  account_domain: "meridianfreight.io"
  opportunity: "Meridian Freight Enterprise — Phase 1 Rollout"
  occurred_at: "2026-12-15T16:00:00Z"
  participants:
    - "Maya Lin (AE, AIOrg)"
    - "Devon Park (VP of Revenue Operations, Meridian Freight Systems)"
    - "Priya Nair (Head of Product, Meridian Freight Systems)"
    - "Carlos Mendez (VP of Finance & Procurement, Meridian Freight Systems)"
  topics:
    - "sandbox-evaluation"
    - "onboarding-friction"
    - "collection-timeout-bug"
    - "okta-scim"
    - "rbac-audit-export"
    - "pricing-objection"
    - "competitor-comparison"
---
# Meridian Freight Systems — Mid-Evaluation Sandbox Debrief

**Date:** December 15, 2026 (16:00 UTC)
**Channel:** Zoom
**Account:** Meridian Freight Systems (`meridianfreight.io`)
**Opportunity:** Meridian Freight Enterprise — Phase 1 Rollout (Technical Validation / Mid-Evaluation)
**Attendees:**
- **Maya Lin** — Account Executive, AIOrg
- **Devon Park** — VP of Revenue Operations, Meridian Freight Systems (Champion)
- **Priya Nair** — Head of Product, Meridian Freight Systems (Technical Evaluator)
- **Carlos Mendez** — VP of Finance & Procurement, Meridian Freight Systems (Economic Buyer)

---

**[00:00:18] Maya Lin (AIOrg):** Thanks everyone for hopping on. We're about two weeks into your three-week sandbox evaluation, and I know you have your CTO demo tomorrow. Devon, Priya, Carlos — how is the trial feeling so far, and what do we need to unblock before Friday when the sandbox window wraps?

**[00:00:42] Devon Park (VP of Revenue Operations, Meridian Freight Systems):** Honestly, the core model has landed way better than I expected. What convinced me is the provenance — when `Account Ear` and `Product Ear` write into separate Call Notes collections and trace straight back to verbatim call lines, I can actually defend where an insight came from. If we cut our call-to-PRD turnaround from three weeks down to under 48 hours before our Q1 board review on February 10, that alone pays for this in executive visibility.

**[00:01:21] Priya Nair (Head of Product, Meridian Freight Systems):** I agree on the product thesis, Maya, and I want to show this to our CTO tomorrow at 2 PM Eastern. That said, we hit a hard blocker in the sandbox this morning that we need help with before that demo.

**[00:01:36] Maya Lin (AIOrg):** Tell me everything about what happened.

**[00:01:41] Priya Nair (Head of Product, Meridian Freight Systems):** We bulk-loaded 28 historical Gong call transcripts into `Account & Prospect Conversations` in our sandbox tenant `meridian-sandbox` using Chrome 131. As soon as the collection crossed 25 child items, triggering a manual run on `Product Researcher` hung in the `running` state for about 90 seconds and then failed with an HTTP 504 timeout. No new version of `Product Gaps` committed, and every downstream node sat stuck in `pending`. I reproduced it three times in a row — when I trimmed the collection back down to 14 transcripts, the exact same run finished in 12 seconds.

**[00:02:26] Maya Lin (AIOrg):** That is a crystal-clear bug report, not user error. I'll pull in our engineering and CS lead today and get on a 30-minute troubleshooting call with you before 11 AM Eastern tomorrow so your CTO demo is clean.

**[00:02:44] Devon Park (VP of Revenue Operations, Meridian Freight Systems):** Appreciate that — because right now our sandbox expires this Friday, December 19, and if the CTO sees a hung run tomorrow, my credibility on the rollout takes a real hit.

**[00:03:01] Priya Nair (Head of Product, Meridian Freight Systems):** While we're on the sandbox experience, one piece of general onboarding feedback: your setup documentation around `append_only` versus `keyed` collections and node access rules was genuinely confusing. My RevOps analyst burned two afternoons trying to figure out whether Call Notes should be `keyed` or `append_only` and how swimlane defaults interact with node-level overrides. There wasn't a single worked example in the docs, so we had to guess until we broke a test collection.

**[00:03:38] Devon Park (VP of Revenue Operations, Meridian Freight Systems):** Yeah, and that ties directly into adoption risk on my side. We rolled out Dust last year and it died on the vine inside 60 days — our 14 AEs completely stopped reading it because summaries had no version history, no role ownership, and reps couldn't verify whether a bullet came from last week's call or six months ago. Because of that scar, my sales and CS managers are skeptical of any new AI tool. For leadership to sign off, we're going to need white-glove onboarding, a dedicated CS check-in every week for the first 30 days, and a contractual support SLA under four hours for Sev-1 blockers.

**[00:04:25] Maya Lin (AIOrg):** Got it — worked onboarding examples, structured 30-day CS check-ins, and Sev-1 SLA terms. Priya, beyond the timeout bug, what capability gaps came up during your technical and security evaluation?

**[00:04:41] Priya Nair (Head of Product, Meridian Freight Systems):** Two concrete product gaps — separate from the bug — came straight out of our InfoSec and IT review. First, we have 340 employees across three business units and IT will not approve manual user management. We need automated Okta SCIM provisioning that syncs Okta groups directly into AIOrg RBAC groups. Right now our analyst is maintaining a manual CSV workaround in the sandbox, which obviously won't fly in production.

**[00:05:17] Carlos Mendez (VP of Finance & Procurement, Meridian Freight Systems):** To put numbers on that: Phase 1 is just our North America Commercial unit at Enterprise tier, but Okta SCIM is the gate to expanding into our European Brokerage and Carrier Ops units in Q2. That Phase 2 expansion is worth roughly $96,000 in additional ARR for you, and IT won't greenlight those 200 extra seats without SCIM.

**[00:05:44] Priya Nair (Head of Product, Meridian Freight Systems):** The second gap is granular RBAC audit log exports. InfoSec requires immutable exports — either scheduled CSV or a SIEM webhook — showing who edited guidance documents, who reverted a context version, and who accessed restricted nodes. Right now we can see version history in the UI, which is nice, but we can't ship an audit trail into Datadog for our SOC 2 review on January 8.

**[00:06:16] Maya Lin (AIOrg):** Both of those make total sense and I'm capturing them verbatim for our product team. Priya, you also mentioned Carrier Ops a second ago — is there a use case there beyond sales and product calls?

**[00:06:29] Priya Nair (Head of Product, Meridian Freight Systems):** Actually, yes — that's the bigger strategic opportunity we hadn't scoped at the start. Our Operations team runs about 60 freight-carrier onboarding calls and partner QBRs a month. If we can plug the exact same Ear-to-Call-Notes pattern into carrier QBRs and feed compliance exceptions into Operations and Legal contexts, AIOrg stops being a RevOps tool and becomes our cross-company operating graph.

**[00:07:03] Carlos Mendez (VP of Finance & Procurement, Meridian Freight Systems):** Let's talk commercial terms before we get ahead of ourselves on Phase 2. Maya, I looked at the Pricing & Packaging sheet you sent over — Enterprise starts at $48,000 ARR with an annual upfront commit. I'll be blunt: I am not signing a $48,000 annual check in January while Okta SCIM is still on the roadmap and our CTO hasn't even seen the demo yet.

**[00:07:32] Maya Lin (AIOrg):** Fair pushback, Carlos. What structure would let you move forward if tomorrow's CTO demo and the January 8 security review go well?

**[00:07:43] Carlos Mendez (VP of Finance & Procurement, Meridian Freight Systems):** Give me a 90-day paid pilot at $12,000 for the North America Commercial team that credits 100% toward the $48,000 Enterprise annual contract once Okta SCIM ships and we hit Devon's 48-hour call-to-PRD benchmark. Also, I have to ask — our platform engineering lead looked at the diagram and said, "Why aren't we just wiring this up ourselves in n8n for $200 a month on top of Gong summaries and Notion AI?" I need a crisp answer for the CFO by Thursday.

**[00:08:21] Devon Park (VP of Revenue Operations, Meridian Freight Systems):** I already pushed back on engineering about n8n, Carlos. n8n can trigger a webhook and dump text into Notion, sure, and Gong can summarize a single call in isolation. Neither one gives us versioned company documents with causal lineage or coordinated downstream updates without diamond-graph race conditions — we'd spend two engineers' salaries maintaining brittle glue scripts and still end up with another stale Notion wiki nobody trusts.

**[00:08:55] Maya Lin (AIOrg):** Devon nailed it, and I'll include a clean one-page comparison against DIY n8n, Dust, and Gong/Notion AI in the commercial packet. Let's confirm our timeline and next steps so nobody drops the ball:
- Tomorrow, **Tuesday, December 16 at 11:00 AM Eastern**: I'll bring our engineering and CS lead onto a 30-minute call with Priya to diagnose the >25-transcript 504 timeout bug before your 2:00 PM CTO demo.
- **Wednesday, December 17**: I will send Carlos and Devon a revised 90-day pilot-to-Enterprise commercial proposal addressing the $48,000 ARR floor, plus our SOC 2 security package and the n8n/Dust comparison sheet.
- **Thursday, December 18**: Devon will send over Meridian's Okta RBAC group matrix and InfoSec questionnaire so we can prep ahead of your **January 8** security review.
- If security clears on January 8, we're targeting contract signature by **January 23** so Phase 1 is live well ahead of your **February 10** Q1 board review.

**[00:09:58] Carlos Mendez (VP of Finance & Procurement, Meridian Freight Systems):** That timeline works for Finance, assuming the pilot structure and SOC 2 docs land Wednesday. We're not ready to sign today, obviously, but get Priya unblocked for tomorrow and we'll keep pushing toward January 23.

**[00:10:14] Devon Park (VP of Revenue Operations, Meridian Freight Systems):** Confirmed — I'll get the Okta group matrix and security questionnaire over Thursday morning. Thanks, Maya.

**[00:10:21] Priya Nair (Head of Product, Meridian Freight Systems):** See you at 11 AM tomorrow.
