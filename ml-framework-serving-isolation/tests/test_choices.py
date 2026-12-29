"""SERVING.md sections 5 and 6: n choices, logprobs, min_tokens, repetition_penalty."""

import pytest

from servelane import RequestError

from support import KA, KB, Backend, drain, make, run, sub
from test_streaming import expect


def single(prompt, limit, seed, **fields):
    engine = make(Backend(spread=True))
    view = run(engine, prompt=prompt, max_tokens=limit, seed=seed, **fields)
    return view["choices"][0]


@pytest.mark.parametrize("temperature", [0, 1, 2])
@pytest.mark.parametrize("n,seed", [(2, 0), (4, 5), (3, 2 ** 32 - 2), (4, 2 ** 32 - 1)])
def test_choice_i_uses_seed_plus_i(temperature, n, seed):
    # "Each is generated on its own from the same prompt, choice i with seed
    # (seed + i) % 2**32"
    fields = {"temperature": temperature, "logprobs": True, "repetition_penalty": 2}
    engine = make(Backend(spread=True))
    view = run(engine, prompt=[1, 2, 3], max_tokens=8, seed=seed, n=n, **fields)
    expected = [single([1, 2, 3], 8, (seed + i) % 2 ** 32, **fields) for i in range(n)]
    assert view["choices"] == expected
    assert view["tokens"] == expected[0]["tokens"]
    assert view["usage"]["completion_tokens"] == 8 * n


@pytest.mark.parametrize("seed", range(40))
def test_streams_of_choices_with_stops(seed):
    # sections 5 and 6: stop sequences and holding back apply to each choice on its own.
    fields = {"temperature": 2, "logit_bias": {"1": 6, "2": 4}, "top_k": 2}
    scores = [{1: 1, 2: 1}] * 14
    raw = []
    for i in range(3):
        view = run(make(Backend({(9,): scores})), prompt=[9], max_tokens=14, seed=seed + i,
                   **fields)
        raw.append(view["tokens"])
    stops = [[[1, 2, 1], [2, 2, 2]], [[2, 1], [1, 1, 1, 2]], [[1, 1, 2], [1, 2]]][seed % 3]
    engine = make(Backend({(9,): scores}))
    request_id = sub(engine, prompt=[9], max_tokens=14, seed=seed, n=3, stop=stops,
                     logprobs=True, **fields)
    received = [[], [], []]
    reasons = [None] * 3
    made = [0] * 3
    for count in range(1, 15):
        running = engine.step()
        view = engine.poll(KA, request_id)
        for i in range(3):
            if reasons[i] is None:
                made[i] = count
                visible, reasons[i] = expect(raw[i][:count], stops, 14)
            else:
                visible = view["choices"][i]["tokens"]
                assert visible == expect(raw[i][:made[i]], stops, 14)[0]
            received[i] += engine.read(KA, request_id, i)
            assert view["choices"][i]["tokens"] == visible == received[i]
            assert view["choices"][i]["finish_reason"] == reasons[i]
            assert len(view["choices"][i]["logprobs"]) == len(visible)
        done = all(reasons)
        assert running is True
        assert view["status"] == ("finished" if done else "running")
        assert view["finish_reason"] == (reasons[0] if done else None)
        if done:
            break
    assert engine.step() is False
    assert engine.poll(KA, request_id)["usage"]["completion_tokens"] == sum(made)
    assert engine.usage(KA)["remaining"] == 10 ** 6 - 1 - sum(made)


def uneven(length=12):
    """A seed for which choice 0 ends on EOS early while choice 1 keeps going."""
    spec = [{0: 1, 7: 3}] * length
    for seed in range(400):
        views = [run(make(Backend({(1,): spec})), prompt=[1], max_tokens=length, seed=seed + i,
                     temperature=1) for i in range(2)]
        first, second = (v["usage"]["completion_tokens"] for v in views)
        if views[0]["finish_reason"] == "stop" and first <= 3 and second >= first + 4:
            return spec, seed, first, views
    pytest.fail("no seed gives choices that end at different times")


@pytest.mark.parametrize("how", ["cancelled", "error"])
def test_ended_choice_keeps_reason_and_output(how):
    # "Cancelling or failing ends every choice that has not ended with reason "cancelled" or
    # "error"; a choice that had ended keeps its reason and output."
    spec, seed, first, views = uneven()
    backend = Backend({(1,): spec})
    engine = make(backend, budget=1000)
    request_id = sub(engine, prompt=[1], max_tokens=12, seed=seed, temperature=1, n=2)
    for _ in range(first):
        engine.step()
    assert engine.poll(KA, request_id)["status"] == "running"
    assert engine.poll(KA, request_id)["finish_reason"] is None
    if how == "cancelled":
        assert engine.cancel(KA, request_id) is True
    else:
        backend.bad_forward = {7}
        engine.step()
    view = engine.poll(KA, request_id)
    # "finish_reason: ... "error" if it failed, else "cancelled" if it was cancelled"
    assert view["finish_reason"] == how
    assert [c["finish_reason"] for c in view["choices"]] == ["stop", how]
    assert view["choices"][0]["tokens"] == views[0]["tokens"]
    assert view["choices"][1]["tokens"] == [7] * first
    assert view["usage"]["completion_tokens"] == 2 * first
    charge = 1 + 2 * first if how == "cancelled" else 0
    assert engine.usage(KA)["remaining"] == 1000 - charge
    assert engine.statement(KA) == [
        {"request_id": request_id, "finish_reason": how, "charge": charge}]
    assert engine.metrics(KA)["completion_tokens"] == 2 * first
    assert engine.step() is False


def test_finish_reason_is_that_of_choice_zero():
    spec, seed, _, views = uneven()
    engine = make(Backend({(1,): spec}))
    view = run(engine, prompt=[1], max_tokens=12, seed=seed, temperature=1, n=2)
    assert view["finish_reason"] == "stop"
    assert [c["tokens"] for c in view["choices"]] == [v["tokens"] for v in views]


@pytest.mark.parametrize("choice", [2, -1, 4, 100, 10 ** 30, True, False, 0.0, 1.0, "0", None,
                                    [0]], ids=range(12))
@pytest.mark.parametrize("finished", [False, True])
def test_bad_choice_number(choice, finished):
    # "A choice that is not an integer from 0 to n - 1 is a RequestError"
    engine = make(Backend({(1,): [5, 6]}))
    request_id = sub(engine, prompt=[1], max_tokens=2, n=2)
    if finished:
        drain(engine)
    with pytest.raises(RequestError):
        engine.read(KA, request_id, choice)
    if finished:
        assert engine.read(KA, request_id, 1) == [5, 6]


def test_read_is_per_choice_and_copies():
    engine = make(Backend({(1,): [5, 6]}))
    request_id = sub(engine, prompt=[1], max_tokens=2, n=2, logprobs=True)
    drain(engine)
    assert engine.read(KA, request_id, 1) == [5, 6]
    assert engine.read(KA, request_id, choice=0) == [5, 6]
    assert engine.read(KA, request_id, 1) == []
    view = engine.poll(KA, request_id)
    view["choices"][0]["tokens"].append(9)
    view["choices"][0]["logprobs"].clear()
    view["choices"][1]["finish_reason"] = "error"
    view["choices"].clear()
    view["usage"]["prompt_tokens"] = 0
    view["tokens"].append(9)
    again = engine.poll(KA, request_id)
    assert again["tokens"] == [5, 6] and again["usage"]["prompt_tokens"] == 1
    assert again["choices"] == [
        {"tokens": [5, 6], "logprobs": [1000, 1000], "finish_reason": "length"}] * 2


def outputs(spec, max_tokens=4, **fields):
    engine = make(Backend({(1,): [spec] * max_tokens}))
    view = run(engine, prompt=[1], max_tokens=max_tokens, **fields)
    return view, view["choices"][0]


PICKS = [
    # scores, fields, tokens, finish reason, logprobs
    ({5: 3, 6: 1}, {}, [5] * 4, "length", [750] * 4),
    ({5: 10, 6: 8}, {"repetition_penalty": 3}, [5, 6, 5, 6], "length",
     [555, 8 * 1000 // 15, 7 * 1000 // 12, 5 * 1000 // 9]),
    ({5: 1}, {"repetition_penalty": 1000}, [5], "stop", [1000]),
    ({5: 2}, {"logit_bias": {"5": -5}, "repetition_penalty": 0}, [], "stop", []),
    ({5: 2, 6: 1}, {"logit_bias": {"5": 4}, "repetition_penalty": 4}, [5, 5, 6], "stop",
     [857, 666, 1000]),
    ({0: 9, 5: 1}, {"min_tokens": 2}, [5, 5], "stop", [1000, 1000]),
    ({0: 9, 5: 1}, {"min_tokens": 4}, [5] * 4, "length", [1000] * 4),
    ({0: 9, 5: 1}, {}, [], "stop", []),
    ({0: 9}, {"min_tokens": 4}, [], "stop", []),
    ({5: 1}, {"min_tokens": 4, "logit_bias": {"5": -1}}, [], "stop", []),
    ({0: 10, 5: 1, 6: 2}, {"min_tokens": 4, "top_k": 1}, [6] * 4, "length", [1000] * 4),
    ({5: 6, 6: 3, 7: 1}, {"top_k": 2}, [5] * 4, "length", [666] * 4),
    ({5: 6, 6: 3, 7: 1}, {"logit_bias": {"6": 1}}, [5] * 4, "length", [545] * 4),
    ({5: 10 ** 30, 6: 10 ** 30}, {}, [5] * 4, "length", [500] * 4),
]


@pytest.mark.parametrize("spec,fields,tokens,reason,logprobs", PICKS, ids=range(len(PICKS)))
@pytest.mark.parametrize("n", [1, 3])
def test_adjusted_scores(n, spec, fields, tokens, reason, logprobs):
    # section 5: bias, then penalty, then clamp at 0, then min_tokens, then top_k; logprobs
    # are "score * 1000 // total" of the adjusted scores after top_k.
    view, choice = outputs(spec, logprobs=True, n=n, **fields)
    assert (choice["tokens"], choice["finish_reason"], choice["logprobs"]) == (
        tokens, reason, logprobs)
    assert view["choices"] == [choice] * n


def test_penalty_counts_held_back_tokens_and_stops_apply():
    view, choice = outputs({5: 10, 6: 8}, repetition_penalty=3, stop=[[5, 6, 5, 9]],
                           logprobs=True)
    assert choice["tokens"] == [5, 6, 5, 6]
    view, choice = outputs({5: 10, 6: 8}, repetition_penalty=3, stop=[[6, 5]], logprobs=True)
    assert (choice["tokens"], choice["logprobs"]) == ([5], [555])


@pytest.mark.parametrize("fields", [{}, {"logprobs": False}])
def test_no_logprobs(fields):
    _, choice = outputs({5: 1}, **fields)
    assert choice["logprobs"] is None


def test_queued_choices():
    engine = make()
    request_id = sub(engine, n=3, logprobs=True)
    assert engine.poll(KA, request_id)["choices"] == [
        {"tokens": [], "logprobs": [], "finish_reason": None}] * 3
    engine.cancel(KA, request_id)
    assert [c["finish_reason"] for c in engine.poll(KA, request_id)["choices"]] == [
        "cancelled"] * 3


@pytest.mark.parametrize("prompt,n,limit", [(1, 4, 1), (3, 2, 7), (10, 4, 100)])
def test_reservation_counts_every_choice(prompt, n, limit):
    # "submit reserves len(prompt) + n * max_tokens"
    from servelane import QuotaError
    need = prompt + n * limit
    with pytest.raises(QuotaError):
        sub(make(budget=need - 1), prompt=[5] * prompt, max_tokens=limit, n=n)
    engine = make(budget=need)
    sub(engine, prompt=[5] * prompt, max_tokens=limit, n=n)
    assert engine.usage(KA)["remaining"] == 0
    drain(engine)
    used = engine.poll(KA, engine.list_requests(KA)[0])["usage"]
    assert engine.usage(KA)["remaining"] == need - prompt - used["completion_tokens"]


@pytest.mark.parametrize("mode", ["forward", "scores"])
def test_failure_of_choices_is_contained(mode):
    backend = Backend({(1,): [5, 66, 7], (2,): [8, 9, 10]}, **{"bad_" + mode: {66}})
    engine = make(backend, budget=1000)
    bad = sub(engine, prompt=[1], max_tokens=3, n=4)
    good = sub(engine, KB, prompt=[2], max_tokens=3, n=4)
    drain(engine)
    view = engine.poll(KA, bad)
    assert [c["finish_reason"] for c in view["choices"]] == ["error"] * 4
    assert engine.usage(KA)["remaining"] == 1000
    assert [c["tokens"] for c in engine.poll(KB, good)["choices"]] == [[8, 9, 10]] * 4
    assert engine.usage(KB)["remaining"] == 1000 - 1 - 12


def split_seed():
    """A seed with which the two choices draw different first tokens from {5, 66}."""
    for seed in range(200):
        first = [run(make(Backend({(1,): [{5: 1, 66: 1}]})), prompt=[1], max_tokens=1,
                     seed=seed + i, temperature=1)["tokens"] for i in range(2)]
        if first[0] != first[1]:
            return seed, first
    pytest.fail("no seed gives different first tokens")


@pytest.mark.parametrize("mode", ["forward", "scores"])
def test_failed_request_gets_no_tokens_from_that_step(mode):
    # section 8: "A request that fails in a step gets no tokens from that step." Only the
    # choice that drew 66 makes the backend raise; the other one gets nothing either.
    seed, first = split_seed()
    backend = Backend({(1,): [{5: 1, 66: 1}] * 4}, **{"bad_" + mode: {66}})
    engine = make(backend, budget=1000)
    request_id = sub(engine, prompt=[1], max_tokens=4, seed=seed, temperature=1, n=2,
                     logprobs=True)
    engine.step()
    assert engine.poll(KA, request_id)["status"] == "running"
    engine.step()
    view = engine.poll(KA, request_id)
    assert view["finish_reason"] == "error"
    assert [c["tokens"] for c in view["choices"]] == first
    assert [c["logprobs"] for c in view["choices"]] == [[500], [500]]
    assert view["usage"]["completion_tokens"] == 2
    assert [engine.read(KA, request_id, i) for i in (0, 1)] == first
    assert engine.metrics(KA)["completion_tokens"] == 2
    assert engine.usage(KA)["remaining"] == 1000


def test_choices_use_the_cache_once():
    backend = Backend()
    engine = make(backend)
    run(engine, prompt=[5] * 9, max_tokens=2, n=4)
    assert backend.positions() == 9 + 4
    backend.calls.clear()
    view = run(engine, prompt=[5] * 9, max_tokens=2, n=4)
    assert view["usage"]["cached_tokens"] == 8
    assert backend.positions() == 1 + 4
    assert engine.metrics(KA)["cached_tokens"] == 8
