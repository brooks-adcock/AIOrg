# Thermo-Nuclear Code Quality Review (Round 2) — `26_12_29_async_chat`

**Verdict: CHANGES REQUESTED (DO NOT MERGE)**

Removing `litellm`, deleting the 225 lines of LiteLLM stream-decoder shims in `deterministic.py`, and collapsing `pending_db_events`/`pending_publish_events` into a single list are clear structural wins. However, this remediation diff still fails the approval bar on four blockers and two should-fix issues: `text_delta` coalescing is dead/untested because `_run_turn_loop` never streams `text_delta`, `execute_queued_chat_turn` leaves `finalize_chat_turn_atomic(pending_events=...)` dead and `seq`-corrupting while keeping an error-path publish race, `BedrockConverseProvider.invoke_stream` has untyped dict-of-dicts state-machine sprawl and subtle Bedrock protocol bugs, test files are crammed to 997–999 lines (dropping `contentBlockDelta` `redactedContent` coverage), and an unrelated `scripts/clear_dogfood.py` change is mixed into the diff.

## Presumptive Blockers Triggered

| Blocker | Evidence |
|---|---|
| Dead logic & false-confidence test | `_run_turn_loop` (`turn.py:243-279`) joins all `text_delta` before yielding once; `emit()`'s `text_delta` coalescing is unreachable and the test in `test_chat_async_turns.py:866-926` never tests `text_delta` coalescing, the 120ms timer flush, or `events_bus.publish_turn_events` |
| Non-atomic error path & latent `seq` bug | `turn.py:691, 713, 747-754` + `turns_store.py:373-385`: redundant pre-finalization flush leaves `pending_events` permanently empty (and double-stamps `seq` if ever non-empty); `except` path flushes 3x and publishes `error` before `fail_chat_turn` commits |
| Protocol bugs & untyped state machine | `providers.py:40-63, 434-542`: chunked `redactedContent` overwrite, silent `{}` on malformed tool JSON, `str(None)` tool input hazard, empty reasoning block replay hazard, unclosed `EventStream`, 110-line untyped `dict[int, dict[str, Any]]` loop |
| File-size ceiling distortion & dropped coverage | `test_chat_async_turns.py` (`999` lines), `test_chat_events_and_streaming.py` (`997` lines, replaced `contentBlockDelta` `redactedContent` instead of covering both), `turn.py` (`753` lines vs `<750` criterion in `plan.md:59`) |

---

## Prioritized Findings

### 1. [Blocker · Structural Contradiction & False-Confidence Test] `text_delta` never streams incrementally, making `text_delta` coalescing dead code and the new coalescing test a false positive

**Where:** `services/api/code/aiorg/chat/turn.py:243-279, 650-666`; `services/api/code/tests/test_chat_async_turns.py:866-926`

1. `_run_turn_loop` buffers every `text_delta` into `iter_text_parts` and yields **one** joined `text_delta` after the LLM stream finishes (`turn.py:247-248, 271-279`). As a result, `emit()`'s `ev_type in {"thinking_delta", "text_delta"}` coalescing branch (`turn.py:655`) is **unreachable for `text_delta`**, and final answers never stream token-by-token to the UI even over `converse_stream`.
2. The new regression assertions in `test_tool_preamble_text_delta_becomes_thinking_before_tool_call_start` (`test_chat_async_turns.py:870-871, 922-925`) create false confidence: they feed `("Org ", "graph ", "ready.")` into `_PreambleProvider` and assert `len(post_text) == 1` and `!= "Org graph graph ready.ready."`, but `_run_turn_loop` already concatenated them into a single `text_delta` before `emit()` was called once. Even a broken double-appending coalescer would pass that assertion.
3. The test also misses two explicit requirements from Milestone 7 / `arch_review.md` F1: it never inspects what `events_bus.publish_turn_events` received, and it never exercises the 120ms periodic flush (`flush_events(force=False)`), leaving flush starvation during long thinking bursts 100% unguarded.

**Remedy:**
- Confront the `text_delta` buffering tradeoff explicitly: if tool-preamble discipline requires buffering text whenever `req.tools` is non-empty, stream `text_delta` directly when `req.tools` is empty (or document clearly that only `thinking_delta` streams on tool-enabled iterations and avoid dead `text_delta` coalescing claims).
- Test the coalescing/flush buffer directly (see Finding #2) across both `< 120ms` coalescing and `>= 120ms` periodic flush, and assert the exact coalesced payload delivered to `events_bus.publish_turn_events`.

---

### 2. [Blocker · Code-Judo Simplification, Latent `seq` Bug & Non-Atomic Failure] `execute_queued_chat_turn` event flushing is split across closures, leaves `finalize_chat_turn_atomic(pending_events=...)` dead & `seq`-corrupting, and races on failure

**Where:** `services/api/code/aiorg/chat/turn.py:630-666, 691, 713, 747-754`; `services/api/code/aiorg/chat/turns_store.py:373-385`

1. `turn.py:691` calls `flush_events(force=True)` immediately before `finalize_chat_turn_atomic(..., pending_events=list(pending_events), last_seq=seq, ...)` (`turn.py:713`). `pending_events` is therefore **always `[]`**, incurring an extra DB transaction + AppSync HTTP POST right before turn completion.
2. Worse, `finalize_chat_turn_atomic`'s `pending_events` contract is a latent bug: `emit()` already incremented `seq` and stamped `"seq"` onto buffered events, but `turns_store.py:373-384` prepends `pending_events` to `terminal` and increments `seq` *again* starting from `last_seq`, which would create a `seq` gap if `pending_events` were ever non-empty.
3. The `except` path (`turn.py:747-753`) calls `flush_events(force=True)`, then `emit({"type": "error", ...}, flush_db=True)` (which flushes a second time), then `flush_events(force=True)` a third redundant time, and only *after* publishing `error` to AppSync opens a separate transaction for `fail_chat_turn`. A client retrying immediately on `error` can hit a `409 Conflict` before `status = 'failed'` commits—the exact race `finalize_chat_turn_atomic` was built to eliminate.
4. `turn.py:659-661` uses `.get('text', '')` instead of `or ""`, which would stringify an explicit `None` as `"None"`.

**Code-Judo Remedy:**
- Extract a small `_TurnEventBuffer` helper (~35 lines, injectable `clock=time.monotonic`) to replace the `nonlocal seq` / `nonlocal last_flush_at` closures:
  - Keep `pending_events` unstamped (or preserve existing `seq` in `finalize_chat_turn_atomic`) and drop the redundant pre-finalization `flush_events(force=True)` so trailing buffered deltas + `ui_effects` + `usage_snapshot` + `done` commit and publish in **one** atomic transaction.
  - Give failure the same atomic commit + `db.after_commit` publish (`fail_chat_turn_atomic`), deleting all 3 flush calls in the `except` block.
  - This also brings `turn.py` (currently **753 lines**) back under `plan.md:59`'s `<750`-line criterion.

---

### 3. [Blocker · Protocol Bugs & Type/Boundary Cleanliness] `BedrockConverseProvider.invoke_stream` has untyped dict-of-dicts sprawl and subtle Bedrock stream bugs

**Where:** `services/api/code/aiorg/llm/providers.py:40-63, 434-542`

1. **Chunked `redactedContent` overwrite:** `providers.py:461-462` and `486-487` overwrite `r_block["redacted_content"]` on every event instead of accumulating bytes (`list[bytes]` / `b"".join(...)`), and don't guard `is not None`. Multi-chunk redacted reasoning bytes would be silently truncated and fail Bedrock validation on replay.
2. **Silent tool-argument corruption:** `providers.py:492` runs `str(tool_delta.get("input", ""))` (turning an explicit `None` into `"None"`), and lines `521-526` swallow `json.JSONDecodeError` silently into `{}` with zero warning log—invoking MCP tools with empty arguments on truncated (`max_tokens`) streams.
3. **Empty reasoning block replay hazard:** If `contentBlockStart` opens a `reasoningContent` block without `redactedContent` and no text/signature deltas follow, lines `511-518` emit `{"reasoningContent": {"reasoningText": {"text": ""}}}` with no signature, which Bedrock rejects on the next turn.
4. **Unclosed `EventStream`:** `stream_resp.get("stream")` (`providers.py:439`) is not closed in a `finally:` block if the consumer aborts early or an exception fires mid-stream.
5. **Structure:** `invoke_stream` is a 110-line method driving an untyped `dict[int, dict[str, Any]]` with magic string keys, asymmetric helpers (`_stream_ensure_text_block` returns `None`, `_stream_ensure_reasoning_block` returns the dict), and a dead fallback in `_converse_stream_block_index` (`event.get("contentBlockIndex", 0)`) left over from the deleted LiteLLM unwrapper.

**Remedy:**
- Replace the 3 helpers and inline loop with a typed `_ConverseStreamAssembler` (small dataclasses for text, reasoning, and tool blocks with `.feed(event)` and `.build_raw()`).
- Close `stream` in a `finally:` block, accumulate `redactedContent` bytes rather than overwriting, skip empty reasoning blocks, guard `None` tool input chunks, and log a `logger.warning` when tool JSON fails to parse. `BedrockConverseProvider.invoke_stream` shrinks to ~12 lines.

---

### 4. [Blocker · File-Size Ceiling & Dropped Test Coverage] Test files are crammed against the 1,000-line ceiling and dropped `contentBlockDelta` `redactedContent` coverage

**Where:** `services/api/code/tests/test_chat_async_turns.py` (**999 lines**); `services/api/code/tests/test_chat_events_and_streaming.py` (**997 lines**, lines `905-908, 996-998`); `services/api/code/tests/test_cdk_stack_and_ci.py:483-488`

1. Both chat test files sit 1–3 lines below the 1,000-line invariant, which already warped the diff: coalescing assertions were wedged into `test_tool_preamble_text_delta_becomes_thinking_before_tool_call_start`, and `litellm` hygiene assertions were wedged into unrelated bundling and streaming tests.
2. In `test_chat_events_and_streaming.py:905-908`, `contentBlockDelta` for `redactedContent` was **replaced** by `contentBlockStart` instead of testing **both** as specified in `plan.md` Task 7.2, leaving `providers.py:486-487` untested.
3. Neither `AnthropicProvider.invoke_stream()` nor `GeminiProvider.invoke_stream()` (both rewritten in this diff) has any streaming test.

**Remedy:**
- Split a focused `services/api/code/tests/test_llm_streaming.py` covering `_ConverseStreamAssembler` / `BedrockConverseProvider.invoke_stream` (both `contentBlockStart` and `contentBlockDelta` `redactedContent` + multi-chunk bytes + malformed tool JSON + empty reasoning guard), `AnthropicProvider`/`GeminiProvider` `invoke_stream`, and zero-`litellm` hygiene.
- Move `_TurnEventBuffer` / 120ms coalescing + AppSync publish tests into a cleanly sized test module well below 1,000 lines.

---

### 5. [Should-Fix · Diff Hygiene & Scope] Unrelated `scripts/clear_dogfood.py` + `scripts/AGENTS.md` changes are mixed into this diff and `change_contract.json`

**Where:** `scripts/clear_dogfood.py`, `scripts/AGENTS.md`, `docs/changes/26_12_29_async_chat/change_contract.json:53-54`

Clearing `node_flags` in `clear_dogfood.py` is unrelated to `26_12_29_async_chat` and was folded into `change_contract.json`'s `touch_list`.

**Remedy:** Commit or stash the `scripts/` change separately and remove those two entries from `docs/changes/26_12_29_async_chat/change_contract.json`.

---

### 6. [Should-Fix · Duplication & Import Hygiene] Duplicated Anthropic thinking-budget logic and redundant lazy imports in `providers.py`

**Where:** `services/api/code/aiorg/llm/providers.py:75, 126-135, 207, 365-374`

The thinking enablement + `budget_tokens` formula is copy-pasted identically between `AnthropicProvider.invoke` (`126-135`) and `BedrockConverseProvider._build_converse_kwargs` (`365-374`), and `_anthropic_api_key` / `_gemini_api_key` are lazily imported inside `__init__` (`75, 207`) even though `providers.py:14-33` already imports 19 symbols from `aiorg.llm.models` at module top with no circular dependency.

**Remedy:** Extract `_anthropic_thinking_config(request, max_tokens)` and move both key-helper imports to the top-level `from aiorg.llm.models import (...)` block.
