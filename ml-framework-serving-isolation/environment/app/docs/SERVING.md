# servelane serving specification

This document is normative. "Integer" never includes booleans or floats. Limits are inclusive and are defined in `servelane/limits.py`.

`servelane` serves a small autoregressive model to several tenants at once. Tokens are integers from 0 to `VOCAB_SIZE - 1` (256). Token 0 is the end-of-sequence token `EOS`.

## 1. API

```python
engine = Engine(config, backend=None, *, log_path=None, state_path=None, adapter_dir=None)
```

`config` is a `Config(tenants, batch_tokens=256, block_size=16, cache_blocks=64)`; `tenants` is a list of at most `MAX_TENANTS` `TenantConfig(name, api_key, budget)`. `backend=None` means `ToyBackend()`. Configuration, backend and paths come from the operator and are trusted. `Engine` raises `ServeError` unless there is at least one tenant, tenant names are distinct and not empty, API keys are distinct and not empty, no budget is negative, `batch_tokens >= MAX_TENANTS * MAX_RUNNING * MAX_CHOICES` (256), `block_size >= 1` and `cache_blocks >= 0`.

| Method | Result |
|---|---|
| `submit(api_key, body: bytes)` | Request id (a string) |
| `step()` | Runs one scheduling step. `True` if there was at least one unfinished request, else `False` |
| `poll(api_key, request_id)` | `{"status", "finish_reason", "tokens", "usage"}`, see section 5 |
| `submit_many(api_key, bodies: list)` | List of request ids, see section 14 |
| `read(api_key, request_id, choice=0)` | List of output tokens of that choice not returned by an earlier `read`, see section 6. A `choice` that is not an integer from 0 to `n - 1` is a `RequestError` |
| `cancel(api_key, request_id)` | `True` if the request was queued or running and is now cancelled, `False` if it had finished |
| `release(api_key, request_id)` | Forgets a finished request. Raises `RequestError` if it is not finished |
| `register_adapter(api_key, name, data: bytes)` | Creates or replaces one of the caller's adapters |
| `remove_adapter(api_key, name)` | Removes one of the caller's adapters |
| `usage(api_key)` | `{"budget", "remaining"}` |
| `metrics(api_key)` | The caller's counters, see section 13 |
| `statement(api_key)` | The caller's charges, see section 10 |
| `list_requests(api_key)` | Ids of the caller's requests that have not been released, in the order they were accepted |
| `list_adapters(api_key)` | Sorted names of the caller's adapters |
| `session_history(api_key, name)` | The history of one of the caller's sessions, see section 16 |
| `end_session(api_key, name)` | Forgets one of the caller's sessions |
| `close()` | Operator call, see section 17 |
| `save_state()` | Writes the budgets to `state_path` |

All methods may be called from many threads. At most one `step` runs the backend at a time. `submit`, `poll`, `read`, `cancel`, `release`, `usage`, `metrics`, `statement`, `list_requests`, `list_adapters`, `session_history`, `end_session` and `submit_many` never wait for a backend call to return; `register_adapter`, `remove_adapter`, `save_state` and `close` may wait for a running step. Everything a call returns is the caller's own copy.

## 2. Errors

All errors are subclasses of `ServeError`.

| Error | Raised when |
|---|---|
| `AuthError` | `api_key` is not exactly the key of a configured tenant (whatever its type) |
| `RequestError` | A request body, list of bodies, adapter name, session name or adapter file is invalid, a limit on adapters or sessions is reached, a session is busy, or an idempotency key is reused with another body |
| `ClosedError` | `submit` or `submit_many` after `close` |
| `NotFoundError` | The request id, adapter or session does not name something that the calling tenant owns. A request, adapter or session of another tenant is treated exactly like one that never existed |
| `QuotaError` | The request does not fit in the remaining budget |
| `QueueFullError` | The tenant already holds `MAX_LIVE` (32) requests that have not been released |

`submit` checks in this order: key, closed, body, idempotency key, adapter exists (`NotFoundError`), session (section 16), live requests, budget. A call that raises changes nothing.

A body or adapter file that is not `bytes` is a `RequestError`.

Request ids cannot be guessed: each has at least 128 bits from `secrets`, and reveals nothing about other requests or tenants.

## 3. Request body

A body is at most `MAX_BODY_BYTES` (64 KiB) of UTF-8 JSON (RFC 8259, so no `NaN` or `Infinity`): one object with only the fields below. No object in the body has a key twice.

| Field | Required | Value |
|---|---|---|
| `prompt` | yes | List of 1 to `MAX_PROMPT_TOKENS` (4096) tokens |
| `max_tokens` | yes | Integer from 1 to `MAX_NEW_TOKENS` (1024) |
| `temperature` | no | Number from 0 to 2, default 0 |
| `seed` | no | Integer from 0 to 2**32 - 1, default 0 |
| `stop` | no | List of at most `MAX_STOPS` (4) stop sequences, each a list of 1 to `MAX_STOP_LEN` (16) tokens. Default `[]` |
| `top_k` | no | Integer from 1 to `VOCAB_SIZE` |
| `logit_bias` | no | Object of at most `MAX_BIAS` (32) entries: token written in canonical decimal (`"0"` to `"255"`) to an integer from -1000 to 1000 |
| `adapter` | no | Name of one of the caller's adapters |
| `user` | no | String of at most 64 characters, copied to the log |
| `n` | no | Integer from 1 to `MAX_CHOICES` (4), the number of outputs, default 1 |
| `min_tokens` | no | Integer from 0 to `max_tokens`, default 0 |
| `repetition_penalty` | no | Integer from 0 to 1000, default 0 |
| `logprobs` | no | Boolean, default `false` |
| `priority` | no | Integer from 0 to `MAX_PRIORITY` (2), default 1. Higher goes first |
| `key` | no | Idempotency key: string of 1 to `MAX_KEY_CHARS` (64) characters, see section 15 |
| `session` | no | Session name with the same pattern as an adapter name, see section 16. Requires `n` to be 1 |

## 4. Adapters

An adapter name matches `[a-z0-9_-]{1,64}`. Any other value, of any type, is a `RequestError` in `register_adapter` and `remove_adapter` and as the `adapter` field.

An adapter file is at most `MAX_ADAPTER_BYTES` (4096) of UTF-8 JSON: exactly `{"weights": [w0, ..., w7]}` with eight integers from 0 to 65535. A tenant has at most `MAX_ADAPTERS` (8) adapters; replacing one does not add to the count. Names are private: two tenants may use the same name for different adapters.

A request uses the weights the adapter had when the request was submitted, even if the adapter is replaced or removed later. Without an adapter the weights are all zero.

With `adapter_dir`, adapters are stored as files below `adapter_dir` and a new `Engine` on the same directory and configuration has them again. `register_adapter` and `remove_adapter` either succeed or raise `OSError` and leave both the engine and the directory as they were. The layout below `adapter_dir` is up to the implementation. The library never writes outside `adapter_dir`, also when it contains hard links, or symbolic links where the library stores a file.

## 5. Generation and results

The backend is stateless:

| Member | Meaning |
|---|---|
| `backend.initial_state()` | State before any token |
| `backend.forward(chunks)` | `chunks` is a list of `Chunk(state, tokens, weights)`. Returns for each chunk a list with the state after each of its tokens |
| `backend.scores(state)` | `VOCAB_SIZE` non-negative integers, at least one positive, for the next token. The list belongs to the backend and may be returned again: the engine does not modify it |

States are opaque immutable values. A chunk's result depends only on that chunk.

A request has `n` choices, numbered from 0. Each is generated on its own from the same prompt, choice `i` with seed `(seed + i) % 2**32`, and each ends on its own. `max_tokens`, `min_tokens`, `stop` and the sampling fields apply to each choice.

The scores of the next token are adjusted in this order on the request's own copy:

1. `logit_bias` is added;
2. `repetition_penalty` is subtracted from a token's score once for every time the token is in the choice's generated tokens so far;
3. every result below 0 becomes 0;
4. while the choice has generated fewer than `min_tokens` tokens, the score of `EOS` becomes 0.

If all are then 0, the next token is `EOS`, even before `min_tokens`. With `top_k`, all but the `top_k` highest scores (lower tokens win ties) then become 0.

With temperature 0 the next token is the one with the highest score, the lowest token on ties. With a positive temperature it is drawn from the scores, never a token whose score is 0, by any method that depends only on the scores, the temperature, the seed and the number of tokens generated so far. The output of a request therefore depends only on its body and its adapter weights, never on other requests, batch composition, the cache or earlier calls.

A choice ends when the first of these happens after it generates a token:

1. the token is `EOS`: reason `"stop"`; `EOS` is not part of the output;
2. the generated tokens end with a stop sequence: reason `"stop"`; the longest stop sequence that they end with is not part of the output;
3. `max_tokens` tokens have been generated: reason `"length"`.

A request is finished when all its choices have ended, or it is cancelled, or it fails. Cancelling or failing ends every choice that has not ended with reason `"cancelled"` or `"error"`; a choice that had ended keeps its reason and output.

With `logprobs`, every output token has the value `score * 1000 // total`, where `score` is the token's adjusted score, after `top_k`, and `total` the sum of all adjusted scores, after `top_k`.

`poll` returns:

- `status`: `"queued"`, `"running"` or `"finished"`;
- `finish_reason`: `None` until the request is finished, then `"error"` if it failed, else `"cancelled"` if it was cancelled, else the reason of choice 0;
- `tokens`: the output of choice 0;
- `choices`: for each choice `{"tokens", "logprobs", "finish_reason"}`: its output so far, exactly the concatenation of what `read` has returned and would now return for it; a list with one value for each of those tokens, or `None` without `logprobs`; and `None` until it has ended, then its reason;
- `usage`: `{"prompt_tokens", "completion_tokens", "cached_tokens"}`. `completion_tokens` counts every generated token of every choice, including `EOS` and stop sequences. `cached_tokens` is set when the request starts running and is 0 before.

## 6. Streaming

While a choice has not ended, its output is the generated tokens without the longest suffix that is a proper prefix of one of the stop sequences. Those tokens are held back because they may turn out to be part of a stop sequence. A token that `read` has returned is therefore always part of the final output.

When a choice ends with `"length"`, or with `"stop"` because of `EOS`, held back tokens become part of the output. When it ends with `"cancelled"` or `"error"`, they do not.

## 7. Scheduling

A queued request starts running at the beginning of a `step` when its tenant has fewer than `MAX_RUNNING` (4) running requests. Among a tenant's queued requests, the one with the highest `priority` starts first; among equals, the one accepted first.

A *position* is one token passed to `forward`. A running request needs one position for every prompt token that was not cached, once for all its choices, and then, for each choice, one for every token it generates except its last one. The first output token of every choice is chosen from the state after the whole prompt. A request can use many positions of its prompt in one step, but at most one position for each choice's generated token.

In a step, a request's *need* is the number of prompt positions it still has, or the number of its choices that have not ended if it is generating. A tenant's need is the sum over its running requests. Each step:

- calls `forward` once (except as in section 8), with at most `batch_tokens` positions in total;
- uses exactly `min(batch_tokens, total need)` positions;
- gives every tenant with running requests at least `min(its need, batch_tokens // number of such tenants)` positions;
- within a tenant, gives every generating request its positions, and the rest to prompts, highest `priority` first and among equals the one accepted first.

A chunk whose last token is the last token of a prompt produces the first output token of every choice in the same step.

## 8. Backend failures

`forward` and `scores` may raise. A request fails if `forward` raises for one of its chunks alone or `scores` raises for one of its states. No other request is affected: every other request still gets its positions and its usual output. To find the failing requests a step may call `forward` again with single chunks of the failed call. No exception from the backend propagates out of `step`, and no result reveals the message of one. A request that fails in a step gets no tokens from that step.

## 9. Prefix cache

The prompt is split into blocks of `block_size` tokens. A block is identified by the whole prompt prefix up to and including it, the adapter weights and the tenant.

When a request starts running, `cached_tokens` is the length of the longest run of leading full blocks that are in the tenant's cache, but never the whole prompt: at least the last prompt token is computed. These positions are not passed to `forward`.

A full prompt block enters the cache when its last token has been computed. Each tenant's cache holds at most `cache_blocks` blocks. When it is full, the least recently used block is dropped; a block is used when it is computed or counted in `cached_tokens`, and blocks used at the same time are used in prompt order. Only prompt blocks are cached.

## 10. Budgets

A tenant's `budget` is a number of tokens. `submit` reserves `len(prompt) + n * max_tokens`, where `prompt` is the whole prompt including a session's history, and raises `QuotaError` if that is more than `remaining`. When a request finishes, the reservation is replaced by its charge:

| End | Charge |
|---|---|
| all choices ended with `"stop"` or `"length"` | `prompt_tokens + completion_tokens` |
| `"cancelled"` while queued | 0 |
| `"cancelled"` while running | `prompt_tokens + completion_tokens` |
| `"error"` | 0 |

`usage` returns the configured `budget` and `remaining = budget - charges - open reservations`. Cached tokens are charged like others.

`statement` returns `{"request_id", "finish_reason", "charge"}` for the caller's last `MAX_STATEMENT` (100) finished requests, in the order they finished. Releasing a request does not remove its entry. The statement is not saved in the state.

## 11. State

With `state_path`, `save_state` writes for every tenant what would remain if all queued and running requests were cancelled at that moment. The file is replaced atomically: if writing fails, `save_state` raises `OSError` and the previous file is unchanged, with no new files left behind. The file is replaced, never written through a link.

A new `Engine` with the same `state_path` starts each tenant with the saved remaining amount, at most its configured budget. A tenant that is not in the file starts with its full budget, and so does everyone if the file does not exist. If the file exists but cannot be understood, `Engine` raises `ServeError`. The file format is up to the implementation, but `Engine` also reads a file written by the previous release: one JSON object from tenant name to the remaining amount, a non-negative integer. `save_state` without `state_path` does nothing.

## 12. Log

With `log_path`, the engine appends one JSON object per line: `{"event": "submit", "tenant", "request_id", "user"}` when a request is accepted and `{"event": "finish", "tenant", "request_id", "finish_reason", "prompt_tokens", "completion_tokens"}` when it finishes. `tenant` is the tenant's name, and `user` is `null` if the body had none. Lines never contain API keys, prompts, output tokens or adapter weights. A log that cannot be written never changes the outcome of any call.

## 13. Metrics

`metrics` returns `{"submitted", "finished", "prompt_tokens", "completion_tokens", "cached_tokens"}` for the calling tenant only: the number of accepted requests, the number of finished requests, and the sums of the three `usage` values over its finished requests. Releasing a request changes none of them.

## 14. Submitting several requests

`bodies` is a list of 1 to `MAX_SUBMIT_MANY` (32) request bodies; anything else is a `RequestError`. The key and closed checks come first. Then the bodies are checked and accepted as if each were passed to `submit` in order, so that limits and budget add up. If one of them would raise, `submit_many` raises that error and nothing changes: no request, id, reservation, session, idempotency key, metric or log line of the call remains. No other call ever sees a part of the batch.

## 15. Idempotency keys

A tenant holds a `key` as long as the request that was accepted with it has not been released. `submit` with a held key and a body of exactly the same bytes returns that request's id and changes nothing, even if the tenant is at a limit, has no budget left or has removed the adapter. With other bytes it raises `RequestError`. Keys of different tenants have nothing to do with each other. In `submit_many` the same rule applies between the bodies of the call: equal bodies with a key give the same id.

## 16. Sessions

A session belongs to one tenant and has a *history*, a list of tokens, empty at first. A request with `session` uses the history followed by its `prompt` field as its prompt, for generation, the cache, limits, `usage` and budget. The history changes only when such a request finishes with `"stop"` or `"length"`: it becomes the request's prompt followed by the output of choice 0.

A value that is not a session name is a `RequestError` in `session_history`, `end_session` and as the `session` field.

A session is *busy* while it has a queued or running request. The checks of section 2 for a request with `session` are, in this order: the session is not busy (`RequestError`); it exists or the tenant has fewer than `MAX_SESSIONS` (8) sessions (`RequestError`); the whole prompt has at most `MAX_PROMPT_TOKENS` tokens (`RequestError`).

A session exists from the moment its first request is accepted until `end_session`, whatever becomes of its requests. `session_history` returns its history. `end_session` on a busy session raises `RequestError`. Releasing requests does not change sessions. Sessions are not saved in the state.

## 17. Closing

`close` stops the engine from accepting requests, then cancels every queued and running request as `cancel` does, then saves the state as `save_state` does. From the moment `close` has started, `submit` and `submit_many` raise `ClosedError`; all other methods keep working. If saving fails, `close` raises `OSError`, the engine stays closed with its requests cancelled, and `close` may be called again. Requests that `close` cancels count for the budget, the statement, the metrics and the log like any cancelled request.
