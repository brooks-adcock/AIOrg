# Implementation Plan — Decoupled Async Chat Worker + AWS AppSync Events (`26_12_29_async_chat`)

## Work Breakdown & Delegation Structure

Per `.agents/skills/source-command-change-groom/SKILL.md`, implementation and test authoring are strictly separated between **Impl Delegee** and **Test Delegee** tasks, with each backend slice verified before dependent work builds on it. All source and test files must remain strictly `<1,000` lines.

---

### Milestone 1–4: Initial Implementation (`e7ca313`, Completed)
- **Task 1.1 & 1.2:** Initial `015_async_chat_turns.sql`, `platform_secrets.py`, `AuthContext` snapshot, `events_bus.py`, `store.py`, and initial unit tests.
- **Task 2.1A, 2.1B & 2.2:** Initial `invoke_stream`, `execute_queued_chat_turn`, `aws_runtime.py` `kind="chat_turn"`, `appsync_authorizer_handler`, `/turns` endpoints, and local worker integration.
- **Task 3.1 & 3.2:** CDK L2 `appsync.EventApi` (`aiorg-prod-chat-events`), `aiorg-chat-events-auth-lambda`, IAM policies, `deploy.sh`/`verify.sh`, and `test_cdk_stack_and_ci.py`.
- **Task 4.1 & 4.2:** Initial `aws-amplify/data` client in `chat-api.ts`, `chat-sidebar.tsx` async turn wiring + Stop button, `chat-api.test.ts`, and `e2e/mcp-and-chat.spec.ts`.

---

### Milestone 5: Backend Remediation (`0cfac93`, Completed)
- **Task 5.1 (Impl Delegee) ✅:** Decomposed `aiorg/llm/` package.
- **Task 5.2 (Impl Delegee) ✅:** Single-source `chat_turn_events`, split `turns_store.py`, unified `_run_turn_loop`, RDS Data API `UniqueViolation` mapping, and hardened `events_bus.py` + `appsync_authorizer_handler`.
- **Task 5.3 (Test Delegee) ✅:** Split and expanded backend test suites (`test_chat.py`, `test_chat_async_turns.py`, `test_devops_aws_runtime.py`, `test_chat_events_and_streaming.py`) under 1,000 lines each.

---

### Milestone 6: Frontend Remediation (`0cfac93`, Completed)
- **Task 6.1 (Impl Delegee) ✅:** Simplified `chat-api.ts` (`appsync_events` + `poll`) and decomposed `ChatSidebar` into `use-chat-turn-stream.ts`, `chat-header.tsx`, `chat-message-list.tsx`, and `chat-composer.tsx`.
- **Task 6.2 (Test Delegee) ✅:** Frontend unit tests (`chat-api.test.ts`) and Playwright E2E mid-turn cancellation test (`e2e/mcp-and-chat.spec.ts`).

---

### Milestone 7: Remove `LiteLLM`, Restore Direct `boto3` Converse Streaming & Coalesce Token Deltas

#### Task 7.1 (Impl Delegee) ✅ — Replace `LiteLLM` with Direct `boto3` `converse_stream` in `aiorg/llm/`, Coalesce 120ms Token Deltas in `turn.py`, and Prune `litellm` from Requirements & Bundling
- **Depends on:** Milestone 6
- **Files:**
  - `services/api/code/aiorg/llm/providers.py` (create, replacing `services/api/code/aiorg/llm/litellm_provider.py`)
  - `services/api/code/aiorg/llm/litellm_provider.py` (delete)
  - `services/api/code/aiorg/llm/__init__.py`
  - `services/api/code/aiorg/llm/models.py`
  - `services/api/code/aiorg/llm/deterministic.py`
  - `services/api/code/aiorg/chat/turn.py`
  - `services/api/requirements.txt`
  - `services/worker/requirements.txt`
  - `devops/prod/cdk/stacks/lambda_bundling.py`
- **Scope:**
  1. **Direct `boto3` `converse_stream` in `services/api/code/aiorg/llm/providers.py` (and delete `litellm_provider.py`):**
     - Move `AnthropicProvider`, `GeminiProvider`, `_get_bedrock_client`, and `BedrockConverseProvider` into `services/api/code/aiorg/llm/providers.py`, delete `services/api/code/aiorg/llm/litellm_provider.py`, and update `services/api/code/aiorg/llm/__init__.py` to import from `aiorg.llm.providers`.
     - In `BedrockConverseProvider.invoke_stream()`, replace `litellm` / `AWSEventStreamDecoder` / `litellm.stream_chunk_builder` with direct `boto3` `converse_stream` block accumulation by `contentBlockIndex`:
       - Handle `contentBlockStart.start` for both `toolUse` (`toolUseId`, `name`, `input_parts`) and `reasoningContent` (`redactedContent`).
       - Handle `contentBlockDelta.delta` for `text` (yielding `LlmStreamEvent(kind="text_delta", text=chunk)`), `reasoningContent` (`text` yielding `LlmStreamEvent(kind="thinking_delta", text=chunk)`, `signature` appended to `signature_parts`, and `redactedContent`), and `toolUse` (`input` JSON chunks appended to `input_parts`).
       - Handle `messageStop.stopReason` and `metadata.usage`, reconstruct the canonical Converse `raw` payload (`output.message.content`, `stopReason`, `usage`), and yield `LlmStreamEvent(kind="response", response=self._response_from_converse_payload(request, raw))`.
     - In `AnthropicProvider.invoke_stream()` and `GeminiProvider.invoke_stream()`, delete `_stream_with_litellm` and `_litellm_completion_kwargs` and delegate to `_default_invoke_stream(self, request)` (checking `self._api_key` when `self._client is None`).
     - Delete the ~220 lines of `LiteLLM`-only helpers from `services/api/code/aiorg/llm/deterministic.py` (`_unwrap_converse_stream_event`, `_split_converse_reasoning_delta`, `_bedrock_content_from_litellm_message`, `bedrock_raw_from_stream_builder`, `yield_litellm_stream_deltas`, `litellm_response_from_built`), leaving `deterministic.py` with only `LocalDeterministicProvider` and deterministic structured-output handlers (~330 lines).
  2. **Coalesce adjacent token deltas within the 120ms flush window (`services/api/code/aiorg/chat/turn.py`):**
     - In `execute_queued_chat_turn` (`turn.py:630-658, 706`), replace the duplicate `pending_db_events` and `pending_publish_events` lists with a single `pending_events: list[dict[str, Any]] = []` so buffered events never alias across two lists.
     - In `emit(event, *, flush_db=True)`, when `not flush_db and event.get("type") in {"thinking_delta", "text_delta"} and pending_events and pending_events[-1].get("type") == event.get("type")`, append `str(event.get("text") or "")` onto `pending_events[-1]["text"]` in place without incrementing `seq`; otherwise increment `seq` and append `{**event, "seq": seq, "turn_id": str(turn_id)}`. Always call `flush_events(force=flush_db)` at the end of `emit` so coalesced deltas flush on schedule every 120ms (`_DELTA_CHECKPOINT_INTERVAL_SECONDS`).
  3. **Remove `litellm` from requirements and `lambda_bundling.py`:**
     - Remove `litellm==1.103.1` from `services/api/requirements.txt` and `services/worker/requirements.txt`.
     - Remove the `shutil.rmtree(out_path / "litellm" / "proxy", ...)` / `shutil.rmtree(out_path / "hf_xet", ...)` and `rm -rf /asset-output/litellm/proxy /asset-output/hf_xet` lines from `devops/prod/cdk/stacks/lambda_bundling.py`.
- **Test criteria:** `./dev_build.sh api && ./dev_build.sh worker && ./dev_start.sh && docker exec -e PYTHONPATH=/app/code aiorg-api-1 pytest -q tests/test_llm_runtime.py tests/test_chat_events_and_streaming.py tests/test_chat_async_turns.py` passes; every file in `services/api/code/aiorg/llm/` and `services/api/code/aiorg/chat/` is `<750` lines; zero occurrences of `litellm` remain in `services/` or `devops/`.

#### Task 7.2 (Test Delegee) ✅ — Add Regression Tests for 120ms Delta Coalescing, `contentBlockStart` Redacted Reasoning & Zero-`LiteLLM` Bundle Hygiene
- **Depends on:** Task 7.1
- **Files:**
  - `services/api/code/tests/test_chat_async_turns.py`
  - `services/api/code/tests/test_chat_events_and_streaming.py`
  - `services/api/code/tests/test_llm_runtime.py`
  - `services/api/code/tests/test_cdk_stack_and_ci.py`
- **Scope:**
  1. In `services/api/code/tests/test_chat_async_turns.py` (staying strictly `<1,000` lines): add a regression test verifying that when a streaming provider yields multiple rapid `thinking_delta` chunks and multiple rapid `text_delta` chunks within the 120ms flush window, `execute_queued_chat_turn` coalesces adjacent same-type chunks into a single `thinking_delta` event and a single `text_delta` event in `chat_turn_events` and `events_bus.publish_turn_events` with exact concatenated text (no double-appending) and contiguous `seq` numbers.
  2. In `services/api/code/tests/test_chat_events_and_streaming.py`: update `test_bedrock_converse_stream_reassembles_reasoning_signature_text_and_tools` to cover `redactedContent` delivered via `contentBlockStart.start.reasoningContent` as well as `contentBlockDelta`, and assert that `aiorg/llm/litellm_provider.py` does not exist and no module under `services/api/code/aiorg/llm/` imports `litellm`.
  3. In `services/api/code/tests/test_cdk_stack_and_ci.py`: assert that `litellm` is absent from `services/api/requirements.txt`, `services/worker/requirements.txt`, and `devops/prod/cdk/stacks/lambda_bundling.py`.
- **Test criteria:** `docker exec -e PYTHONPATH=/app/code aiorg-api-1 pytest -q` and `devops/prod/cdk/.venv/bin/pytest -q services/api/code/tests/test_cdk_stack_and_ci.py` pass with 0 failures, and `wc -l services/api/code/tests/*.py` confirms all test files remain `<1,000` lines.
