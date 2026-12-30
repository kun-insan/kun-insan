"""Synthetic data only."""

import datetime as dt

import pytest

from kun_insan import Ask, MemoryStore, Predictions, Rules, Skill
from kun_insan.predictions import PERMISSION_LEVEL, same_answer

FINANCE = Skill(
    "Finance",
    "finance",
    [
        Ask("tell_me", "your monthly target"),
        Ask("give_access", "your budget sheet"),
        Ask("look_at", "last month's costs"),
        Ask("tell_me", "your biggest cost"),
    ],
)


class Clock:
    def __init__(self):
        self.day = dt.date(2026, 1, 1)

    def __call__(self):
        return self.day

    def skip(self, days):
        self.day += dt.timedelta(days=days)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path):
    return MemoryStore.create(tmp_path / "me.kunstore", "a long passphrase")


@pytest.fixture
def coach(store, clock):
    return Predictions(store, lambda *_: "yes", skills=[FINANCE], today=clock)


def play(coach, results, topic="finance"):
    """'+' is a hit, '-' is a miss. Returns the outcomes."""
    outcomes = []
    for r in results:
        coach.predict(topic, f"q{len(coach.log())}")
        outcomes.append(coach.record(topic, "yes" if r == "+" else "no"))
    return outcomes


# --- predict and record -------------------------------------------------


def test_guess_is_saved_before_the_answer(coach, store):
    p = coach.predict("finance", "Buy it?")
    assert p.guess == "yes"
    saved = store.get_state("predictions")["log"]
    assert saved[0]["guess"] == "yes" and "actual" not in saved[0]


def test_record_without_a_prediction_is_refused(coach):
    with pytest.raises(LookupError):
        coach.record("finance", "yes")
    play(coach, "+")
    with pytest.raises(LookupError):
        coach.record("finance", "yes")


def test_same_question_keeps_the_first_guess(store, clock):
    guesses = iter(["no", "yes"])
    coach = Predictions(store, lambda *_: next(guesses), today=clock)
    first = coach.predict("finance", "Buy it?")
    assert coach.predict("finance", "Buy it?") == first
    assert not coach.record("finance", "yes").hit


def test_unanswered_question_is_not_scored(coach):
    coach.predict("finance", "first")
    coach.predict("finance", "second")
    assert coach.record("finance", "yes").hit
    p = coach.progress()[0]
    assert (p.correct, p.counted) == (1, 1)


def test_only_the_topics_memory_is_given_to_the_guesser(store, clock):
    said = {"source": "conversation", "origin": "stated", "stability": "changing"}
    store.add("finance", "Saves monthly", **said)
    store.add("routine_health", "Sleeps late", **said)
    seen = []
    Predictions(store, lambda t, q, m: seen.extend(m), today=clock).predict("finance", "q")
    assert [e["content"] for e in seen] == ["Saves monthly"]


def test_i_dont_know_counts_as_not_correct(store, clock):
    coach = Predictions(store, lambda *_: None, today=clock)
    assert coach.predict("finance", "q").guess is None
    out = coach.record("finance", "yes")
    assert not out.hit and out.miss.guess is None


@pytest.mark.parametrize(
    "a, b, same",
    [
        ("Yes.", " yes", True),
        ("نَعَم", "نعم!", True),
        ("yes", "yes but later", False),
        ("will buy", "will not buy", False),
        ("...", "!!!", False),
    ],
)
def test_default_match(a, b, same):
    assert same_answer(a, b) is same


# --- unlock gate --------------------------------------------------------


def test_exact_threshold(coach):
    outcomes = play(coach, "--+++++++")
    assert not any(o.unlocked_now for o in outcomes)
    assert not coach.is_unlocked("finance")
    assert play(coach, "+")[0].unlocked_now
    assert coach.is_unlocked("finance")
    assert not play(coach, "+")[0].unlocked_now


def test_only_the_last_ten_count(coach):
    play(coach, "+++++++---")  # 7 of 10
    play(coach, "+")  # the first hit drops out: still 7 of 10
    p = coach.progress()[0]
    assert (p.correct, p.counted, p.unlocked) == (7, 10, False)


def test_window_expiry(coach, clock):
    play(coach, "+++++++")
    clock.skip(14)
    assert coach.progress()[0].correct == 7
    clock.skip(1)
    assert coach.progress()[0].correct == 0
    assert not play(coach, "+")[0].unlocked_now


def test_topics_are_scored_separately(coach):
    play(coach, "++++++++", topic="work")
    assert coach.is_unlocked("work") and not coach.is_unlocked("finance")


def test_open_skill_stays_open_until_the_user_forgets_it(coach, clock):
    play(coach, "++++++++")
    clock.skip(60)
    play(coach, "---")
    assert coach.is_unlocked("finance")
    coach.forget_topic("finance")
    assert not coach.is_unlocked("finance") and coach.log("finance") == []


def test_threshold_is_configurable(store, clock):
    coach = Predictions(store, lambda *_: "yes", rules=Rules(2, 3, 1), today=clock)
    assert play(coach, "-++")[-1].unlocked_now
    with pytest.raises(ValueError):
        Rules(correct_needed=11)


# --- misses -------------------------------------------------------------


def test_miss_is_routed_to_the_orchestrator(coach):
    coach.predict("finance", "Buy it?")
    miss = coach.record("finance", "Not now").miss
    assert (miss.question, miss.guess, miss.actual) == ("Buy it?", "yes", "Not now")


def test_three_misses_in_a_row_go_to_the_auditor(coach):
    outcomes = play(coach, "--+--")
    assert all(o.audit_item is None for o in outcomes)
    play(coach, "-", topic="work")
    item = play(coach, "-")[0].audit_item
    assert item["type"] == "repeated_miss" and item["block"] == "finance"
    assert "3" in item["question_for_user"]["en"]
    assert "3" in item["question_for_user"]["ar"]


# --- progress -----------------------------------------------------------


def test_progress_says_what_is_missing(coach):
    play(coach, "+++++++--")
    p = coach.progress()[0]
    assert (p.correct, p.counted, p.missing) == (7, 9, 1)
    assert len(p.asks) == 3
    assert "7 correct out of 9" in p.text("en")
    assert "3. Look at: last month's costs" in p.text("en")
    assert "7 صحيحة من 9" in p.text("ar")


def test_missing_counts_hits_that_will_drop_out(coach):
    play(coach, "+++++++---")  # the next hits push out older hits first
    p = coach.progress()[0]
    outcomes = play(coach, "+" * p.missing)
    assert outcomes[-1].unlocked_now and not any(o.unlocked_now for o in outcomes[:-1])


def test_answered_questions_are_not_asked_again(coach):
    coach.predict("finance", "your monthly target")
    coach.record("finance", "10k")
    assert [a.text for a in coach.progress()[0].asks][-1] == "your biggest cost"


# --- agreed advice ------------------------------------------------------


def test_one_small_step_at_a_time(coach, store):
    coach.agree("Draft before publishing", ["Write a draft", "Ask one person"])
    coach.agree("Sleep earlier", ["Phone away at 11"])
    assert store.list("agreed_advice")[0]["date"] == "2026-01-01"
    step = coach.next_step()
    assert (step.text, step.number, step.total) == ("Write a draft", 1, 2)
    coach.finish_step(step)
    coach.finish_step(step)  # twice is harmless
    assert coach.next_step().text == "Ask one person"
    coach.finish_step(coach.next_step())
    assert coach.next_step().text == "Phone away at 11"
    coach.finish_step(coach.next_step())
    assert coach.next_step() is None


def test_forgotten_advice_leaves_nothing_behind(coach, store):
    entry = coach.agree("Draft first", ["Write a draft"])
    coach.forget_advice(entry["id"])
    assert "draft" not in store.export_json().lower()


def test_advice_deleted_from_memory_stops_its_steps(coach, store):
    entry = coach.agree("Draft first", ["Write a draft"])
    store.delete(entry["id"])
    assert coach.next_step() is None


def test_advice_needs_steps(coach, store):
    with pytest.raises(ValueError):
        coach.agree("Something", [])
    assert store.list() == []


# --- limits and saving --------------------------------------------------


def test_level_one_and_memory_is_never_changed_by_scoring(coach, store):
    assert PERMISSION_LEVEL == 1
    play(coach, "---++++++++")
    assert store.list() == []


def test_progress_survives_reopen_and_export(coach, store, clock, tmp_path):
    play(coach, "+++++++")
    coach.agree("Draft first", ["Write a draft"])
    reopened = MemoryStore.open(tmp_path / "me.kunstore", "a long passphrase")
    copy = MemoryStore.create(tmp_path / "copy.kunstore", "x")
    copy.import_json(store.export_json())
    for s in (reopened, copy):
        c = Predictions(s, lambda *_: "yes", skills=[FINANCE], today=clock)
        assert c.next_step().text == "Write a draft"
        assert play(c, "+")[0].unlocked_now
