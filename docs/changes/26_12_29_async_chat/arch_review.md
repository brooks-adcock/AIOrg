# Architecture Review — `26_12_29_async_chat` (`LiteLLM` Removal & Delta Coalescing Remediation Plan)

**Reviewed:** 2026-12-29 · **Plan version:** Remediation Plan (`litellm_removal_plan.md`, 4 steps) + `plan.md` (Milestones 1–6 completed)

## Verdict

Removing `litellm` in favor of direct `boto3` `converse_stream` reassembly inside the decomposed `aiorg/llm/` package and coalescing adjacent token deltas within the 120ms flush window is the right boring, AWS-native architecture: it eliminates 145 MiB of Lambda bloat, cold-start latency, `CVE-2026-35030`, and the `litellm.proxy` production `ModuleNotFoundError` while cutting DB/AppSync write amplification during thinking/text bursts. However, **two blockers and two should-fix issues in `litellm_removal_plan.md` must be resolved before `/change_build`**: Step 2's delta coalescing will double-append text (or starve 120ms flushes) because `pending_db_events` and `pending_publish_events` alias the same `dict` objects in `turn.py`, and the remediation steps are in a standalone file while `plan.md`, `prd.md`, `testing_plan.md`, and `change_contract.json` still mark all tasks `✅` and require `litellm`.

## What already exists

Reuse directly — do not rebuild:
- **Direct `boto3` Converse request & response builders:** `BedrockConverseProvider._build_converse_kwargs()` and `BedrockConverseProvider._response_from_converse_payload()` in `services/api/code/aiorg/llm/litellm_provider.py:405-511`, plus `_encode_bedrock_messages()` in `services/api/code/aiorg/llm/models.py:452-498` and `_extract_provider_reasoning_blocks()` in `services/api/code/aiorg/chat/turn.py:130-140`.
- **Pre-`LiteLLM` `converse_stream` block accumulator:** Commit `e7ca313:services/api/code/aiorg/llm.py:974-1113`, which already reassembles `text`, `toolUse` JSON input chunks, and `reasoningContent` (`reasoningText.text`, `reasoningText.signature`, `redactedContent`) by `contentBlockIndex` and passes `raw` into `_response_from_converse_payload()`.
- **Non-streaming fallback stream helper:** `_default_invoke_stream()` in `services/api/code/aiorg/llm/models.py:126-133` for `AnthropicProvider`, `GeminiProvider`, and `LocalDeterministicProvider`.
- **Bedrock stream reassembly regression test:** `test_bedrock_converse_stream_reassembles_reasoning_signature_text_and_tools` in `services/api/code/tests/test_chat_events_and_streaming.py:874-998`.

## Findings (Remediation Plan — `litellm_removal_plan.md`)

### F1 — Step 2 delta coalescing aliases the same `dict` across `pending_db_events` and `pending_publish_events` and risks 120ms flush starvation · Blocker
**Where:** `litellm_removal_plan.md` Step 2 (lines 29–33); `services/api/code/aiorg/chat/turn.py:630-658, 706`
**Quote:**
> `litellm_removal_plan.md:32`: "In `execute_queued_chat_turn`'s `emit(event, *, flush_db=...)`, when `not flush_db` and `event.get("type") in {"thinking_delta", "text_delta"}` and `pending_db_events` ends with an unflushed event of the same `type`, append `event["text"]` onto the trailing buffered event in `pending_db_events` and `pending_publish_events` instead of allocating a new `seq` row per token chunk."

**What the plan does:** Instructs the implementer to append `event["text"]` onto the trailing event in both `pending_db_events` and `pending_publish_events` when coalescing adjacent `thinking_delta` or `text_delta` chunks.

**Why it's a problem:**
1. **Shared-reference double mutation:** In `services/api/code/aiorg/chat/turn.py:654-656`, `emit()` creates a single `ev = {**event, "seq": seq, "turn_id": str(turn_id)}` and appends that same `dict` reference to both `pending_db_events` and `pending_publish_events` (`pending_db_events[-1] is pending_publish_events[-1]`). Appending `event["text"]` to `pending_db_events[-1]["text"]` and then to `pending_publish_events[-1]["text"]` mutates the same dictionary twice, duplicating every coalesced token chunk after the first (`"Step 1. "` + `"Step 2."` becomes `"Step 1. Step 2.Step 2."`). Moreover, `pending_db_events` and `pending_publish_events` are always appended and cleared at the exact same lines (`turn.py:644-646`), so keeping two lists serves no purpose.
2. **120ms flush starvation if `flush_events` is skipped on coalesce:** During an LLM thinking or answer burst, `_run_turn_loop` emits only `thinking_delta` or `text_delta` (`flush_db=False`). If `emit()` coalesces into the trailing buffered event and returns without calling `flush_events(force=False)`, `(time.monotonic() - last_flush_at) >= _DELTA_CHECKPOINT_INTERVAL_SECONDS` is never checked and all deltas remain buffered in memory until the entire LLM call finishes.

**Well-trodden alternative:**
1. Replace `pending_db_events` and `pending_publish_events` in `execute_queued_chat_turn` (`turn.py:630-658, 706`) with a single `pending_events: list[dict[str, Any]] = []`.
2. In `emit(event, *, flush_db=True)`: if `not flush_db and event.get("type") in {"thinking_delta", "text_delta"} and pending_events and pending_events[-1].get("type") == event.get("type")`, append `str(event.get("text") or "")` to `pending_events[-1]["text"]` **without** incrementing `seq`; otherwise increment `seq` and append `{**event, "seq": seq, "turn_id": str(turn_id)}`. In both branches, call `flush_events(force=flush_db)` so the 120ms window flushes coalesced chunks on schedule.

**Precedent:** `services/api/code/aiorg/chat/turn.py:638-658`.
**Cost of changing:** 1 file (`services/api/code/aiorg/chat/turn.py`), ~10 lines simpler.
**Status:** ✅ applied

---

### F2 — Remediation plan is isolated in `litellm_removal_plan.md` while `plan.md`, `prd.md`, `testing_plan.md`, and `change_contract.json` still mandate `litellm` and mark all tasks `✅` · Blocker
**Where:** `litellm_removal_plan.md` Steps 1–4 (lines 18–52); `plan.md:19-39`; `prd.md:11, 13, 78`; `testing_plan.md:24, 28, 33`; `change_contract.json:3, 11, 21, 32`
**Quote:**
> `change_contract.json:11`: `"Follow well-established libraries and constructs; hand-rolling LLM wire protocols, tokens, WebSocket framing, local-only SSE shims for async turns, or L1 CloudFormation boilerplate where L2 exists is prohibited (litellm, PyJWT, aws-amplify/data, @tanstack/react-query, CDK L2 appsync.EventApi)."`
> `litellm_removal_plan.md:46-52`: Lists `decision_log.md`, `approach.md`, `plan.md`, `notes.md`, `change_contract.json` as Step 4, omitting `prd.md` and `testing_plan.md`, and leaving all tasks in `plan.md` marked `✅`.

**What the plan does:** Places the remediation steps in a separate `litellm_removal_plan.md` file, defers updating `plan.md` and `change_contract.json` to Step 4, omits `prd.md` and `testing_plan.md` from the doc sync list, and does not split the remediation into `Impl Delegee` and `Test Delegee` tasks in `plan.md`.

**Why it's a problem:**
- `/change_build` (`source-command-change-build/SKILL.md:21-38`) reads `docs/changes/<branch_name>/plan.md` (not `litellm_removal_plan.md`), stops immediately when all tasks in `plan.md` are `✅`, and blocks if any step's `Files:` is absent from `change_contract.json`'s `touch_list` or if implementation and test files are mixed in one step.
- Leaving `prd.md` and `testing_plan.md` demanding `litellm` creates a direct contract conflict for implementation and review subagents.

**Well-trodden alternative:**
1. Integrate the remediation directly into `docs/changes/26_12_29_async_chat/plan.md` as **Milestone 7: Remove `LiteLLM`, Restore Direct `boto3` Converse Streaming & Coalesce Token Deltas**, split into:
   - **Task 7.1 (`Impl Delegee`):** `services/api/code/aiorg/llm/providers.py`, `services/api/code/aiorg/llm/__init__.py`, `services/api/code/aiorg/llm/models.py`, `services/api/code/aiorg/llm/deterministic.py`, `services/api/code/aiorg/chat/turn.py`, `services/api/requirements.txt`, `services/worker/requirements.txt`, `devops/prod/cdk/stacks/lambda_bundling.py` (plus deleting `services/api/code/aiorg/llm/litellm_provider.py`).
   - **Task 7.2 (`Test Delegee`):** `services/api/code/tests/test_chat_events_and_streaming.py`, `services/api/code/tests/test_chat_async_turns.py`, `services/api/code/tests/test_llm_runtime.py`, `services/api/code/tests/test_cdk_stack_and_ci.py`.
2. Update `approach.md`, `prd.md`, `testing_plan.md`, `distillation.md`, `decision_log.md` (`D7`), and `change_contract.json` (`goal`, `constraints`, `acceptance_checks`, `touch_list`) during `/change_arch_review` so `/change_build` can execute Task 7.1 immediately, and remove the redundant `litellm_removal_plan.md`.

**Precedent:** `docs/changes/26_12_29_async_chat/plan.md` Milestones 5 & 6 (`Impl Delegee` / `Test Delegee` split).
**Cost of changing:** Updates change docs in `docs/changes/26_12_29_async_chat/` and removes `litellm_removal_plan.md`.
**Status:** ✅ applied

---

### F3 — Delete `litellm_provider.py` cleanly instead of keeping a re-export alias, and handle `contentBlockStart.start.reasoningContent` · Should-fix
**Where:** `litellm_removal_plan.md` Step 1 (lines 20, 25); `services/api/code/aiorg/llm/__init__.py:14`
**Quote:**
> `litellm_removal_plan.md:20`: `- services/api/code/aiorg/llm/providers.py (rename from litellm_provider.py and keep a thin re-export alias or update aiorg/llm/__init__.py)`
> `litellm_removal_plan.md:25`: `direct boto3 converse_stream block accumulation by contentBlockIndex (text, toolUse JSON delta accumulation, and reasoningContent preserving reasoningText.text, reasoningText.signature, and redactedContent)`

**What the plan does:**
1. Leaves open keeping `services/api/code/aiorg/llm/litellm_provider.py` as a thin re-export alias alongside `providers.py`.
2. Restores `e7ca313`'s `converse_stream` loop, which only handled `reasoningContent` inside `contentBlockDelta` and ignored `contentBlockStart.start.reasoningContent`.

**Why it's a problem:**
1. `services/api/code/aiorg/llm/__init__.py:14` is the sole importer of `aiorg.llm.litellm_provider` across the entire repo. Keeping a dead `litellm_provider.py` alias after removing `litellm` leaves misleading technical debt.
2. In AWS Bedrock's Converse Stream API, `redactedContent` on a `ReasoningContentBlock` can be delivered in `contentBlockStart.start.reasoningContent.redactedContent` or `contentBlockDelta.delta.reasoningContent.redactedContent`. Ignoring `contentBlockStart.start.reasoningContent` silently drops `redactedContent` when delivered at block start.

**Well-trodden alternative:**
1. Delete `services/api/code/aiorg/llm/litellm_provider.py`, create `services/api/code/aiorg/llm/providers.py`, and update `services/api/code/aiorg/llm/__init__.py` to import from `aiorg.llm.providers`.
2. In `BedrockConverseProvider.invoke_stream()`, handle `"reasoningContent" in start` inside `contentBlockStart` (initializing the `reasoningContent` block and capturing `redactedContent` if present) in addition to `contentBlockDelta`.

**Precedent:** `services/api/code/aiorg/llm/__init__.py:14`, AWS Bedrock ConverseStream `ContentBlockStart` specification.
**Cost of changing:** 0 extra files; 6 lines in `providers.py`.
**Status:** ✅ applied

---

### F4 — Verification criteria in §3 claim tests for `<65 MiB` / zero `litellm` and delta coalescing that do not exist yet · Should-fix
**Where:** `litellm_removal_plan.md` §3 (lines 60–63); `services/api/code/tests/test_cdk_stack_and_ci.py:468-483`; `services/api/code/tests/test_chat_async_turns.py`
**Quote:**
> `litellm_removal_plan.md:61-63`: `(verify test_bedrock_converse_stream_reassembles_reasoning_signature_text_and_tools, test_llm_runtime.py, test_chat.py, test_chat_async_turns.py, test_chat_events_and_streaming.py, and test_devops_aws_runtime.py all pass). 2. Verify CDK synthesis & Lambda bundle size (<65 MiB, zero litellm imports): devops/prod/cdk/.venv/bin/pytest -q services/api/code/tests/test_cdk_stack_and_ci.py`

**What the plan does:** Cites existing test commands as verification for Step 2 (120ms delta coalescing) and Step 3 (zero `litellm` in requirements/bundling/code), without adding tests that actually assert those properties.

**Why it's a problem:**
- `test_cdk_stack_and_ci.py` mocks `pip install` on a synthetic `flask==1` fixture and never asserts that `litellm` is absent from `services/api/requirements.txt`, `services/worker/requirements.txt`, `lambda_bundling.py`, or `services/api/code/aiorg/llm/`.
- `test_chat_async_turns.py` does not test that rapid adjacent `thinking_delta` or `text_delta` events within `_DELTA_CHECKPOINT_INTERVAL_SECONDS` are coalesced into a single `seq` row in `chat_turn_events` and a single published event in AppSync Events.

**Well-trodden alternative:** In Task 7.2 (`Test Delegee`), add:
1. A regression test in `test_chat_async_turns.py` emitting multiple rapid `thinking_delta` and `text_delta` chunks within the 120ms window and asserting they coalesce into one `thinking_delta` row and one `text_delta` row in `chat_turn_events` with contiguous `seq` numbers and complete concatenated text.
2. Assertions in `test_cdk_stack_and_ci.py` and `test_chat_events_and_streaming.py` verifying that `litellm` does not appear in `services/api/requirements.txt`, `services/worker/requirements.txt`, `devops/prod/cdk/stacks/lambda_bundling.py`, or `services/api/code/aiorg/llm/`.

**Precedent:** `services/api/code/tests/test_chat_async_turns.py:843-914`, `services/api/code/tests/test_cdk_stack_and_ci.py:468-483`.
**Cost of changing:** ~35 lines across `test_chat_async_turns.py` and `test_cdk_stack_and_ci.py` in Task 7.2.
**Status:** ✅ applied

---

## Accepted as-is (from initial review & Milestone 5–6 implementation)

- **Direct `boto3` (`converse` + `converse_stream`) + `httpx` behind `LlmProvider` instead of `LiteLLM`:** Production enforces `LLM_BACKEND=bedrock` (`assert_llm_config()`), `boto3` is already required in every Lambda, and direct `converse_stream` block accumulation (~85 lines) is smaller, faster, and free of `LiteLLM`'s 145 MiB dependency tree, `CVE-2026-35030`, and `litellm.proxy` import failures.
- **Delegating `AnthropicProvider.invoke_stream()` and `GeminiProvider.invoke_stream()` to `_default_invoke_stream()`:** Production never uses `LLM_BACKEND=direct`, and `_default_invoke_stream()` preserves the `httpx.Client` test seam and full `LlmStreamEvent` contract (`thinking_delta`, `text_delta`, `response`) without extra dependencies.
- **Prior Architecture Review Findings (Initial Plan F1–F7):** All 7 findings from the initial architecture review (`PyJWT` HS256 channel tokens + `CHAT_EVENTS_SIGNING_SECRET`, `aws-amplify/data` browser client, `015_async_chat_turns.sql` RLS + `chat_turns_one_active_per_thread_idx` + separated orphan sweep, full `AuthContext` snapshot + worker deps, Bedrock `reasoningContent.signature` preservation, CDK L2 `appsync.EventApi` + least-privilege IAM) remain `✅ applied`.
