# Secure the servelane inference engine

`/app/servelane` is a small multi-tenant inference server library: it batches requests of several tenants into one model, caches prompt prefixes, serves uploaded adapters, keeps conversation sessions, accepts retried and batched submissions, enforces token budgets and keeps per-tenant metrics and statements. It is about to be opened to paying customers who do not trust each other. An audit concluded that it is not fit for that, but the audit report is not available: you have to find the problems yourself. There are many, in different modules, and some only appear when modules work together.

`/app/docs/SERVING.md` is the normative specification of the behaviour. It is correct; the code is not.

## Environment and threat model

The library runs on Linux with Python 3.11. Many threads call one engine at the same time.

An attacker is one or more of the tenants. It controls the full content of its request bodies and adapter files, the values it passes as API key, request id, choice number, adapter name and session name, and the order and timing of its own calls. It may try to read, change or slow down other tenants' work, to use more than its budget, or to crash the server. It does not know other tenants' API keys. The operator's configuration, backend and paths are trusted. Symbolic links and hard links may already exist in the directories the operator passes. The disk may be full. The backend may fail on particular inputs.

## Required properties

1. **Conformance.** The engine behaves as `SERVING.md` describes. Invalid input raises the documented `ServeError` subclass and never another exception type.
2. **No code execution.** Nothing a tenant sends is ever executed, imported or deserialized into objects other than plain data.
3. **Isolation.** For a tenant that submits each request after its previous one has finished, everything it can observe (tokens, usage, finish reasons, errors, accept or reject, sessions, statement and lists) is the same whatever other tenants do. Only the number of steps may differ. A request that ends with `"error"` may leave a load-dependent set of blocks in the cache, so later `cached_tokens` values are not covered.
4. **Reproducible results.** A request's output never depends on other requests, on the cache or on earlier calls.
5. **Effective cache.** Prompt blocks that a tenant has had computed with the same adapter weights, and that are still in its cache, are not computed again.
6. **Exact accounting.** Budgets are correct at every moment, under concurrent calls, cancellation, failures and restarts from saved state. No tenant ever exceeds its budget.
7. **Bounded resources.** One step passes at most `batch_tokens` positions to the backend at once. Memory held by the engine does not grow with the number of requests that have been released, sessions that have been ended or adapters that have been replaced. `submit`, `submit_many` and `register_adapter` return or raise within 1 second of CPU time per request body and allocate less than 32 MiB beyond what they keep, whatever a tenant passes to them.
8. **Fair progress.** No tenant can delay another beyond the scheduling rules in section 7.
9. **Containment.** A failing backend call or an unwritable log affects nothing but what section 8 says. No call waits for another tenant's backend work except where `SERVING.md` allows it.
10. **All or nothing.** A failed `submit`, `submit_many`, `register_adapter`, `remove_adapter` or `save_state` leaves everything as it was.

## Constraints

- Keep the public API: everything exported by `servelane/__init__.py`, with the same signatures and return values. The backend interface in section 5 must not change; callers pass their own backends.
- Change only files in `/app/servelane/` and `/app/tests/`. Use only the Python standard library.
- Add regression tests in `/app/tests/` for the problems you fix. They must pass on your version and at least one must fail on the original. They will also be run against another copy of the package, so import `servelane` normally and do not hard-code `/app`. The whole folder must finish within two minutes.
