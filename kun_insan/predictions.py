"""Predictions + unlock gate (task 02): the life coach.

It guesses what the user will say, logs the guess before they answer, and keeps
score per topic. Enough correct guesses open that topic's skill. It also turns
advice the user agreed to into one small step at a time.

Permission level 1 (suggest) forever: nothing here triggers an action. Misses
and repeated misses are returned to the caller for the orchestrator and auditor.
"""

from __future__ import annotations

import datetime as dt
import unicodedata
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .memory_store import Entry, MemoryStore

PERMISSION_LEVEL = 1
STATE = "predictions"
ADVICE_BLOCK = "agreed_advice"

# (topic, question, the memory entries of that topic) -> guess, or None for "I don't know"
Guess = Callable[[str, str, list[Entry]], "str | None"]
# (guess, actual) -> is it the same answer?
Match = Callable[[str, str], bool]


@dataclass(frozen=True)
class Rules:
    """docs/rules.md: 8 correct of the last 10, within two weeks."""

    correct_needed: int = 8
    out_of: int = 10
    days: int = 14
    misses_to_flag: int = 3

    def __post_init__(self) -> None:
        if not 1 <= self.correct_needed <= self.out_of:
            raise ValueError("correct_needed must be between 1 and out_of")
        if self.days < 1 or self.misses_to_flag < 1:
            raise ValueError("days and misses_to_flag must be at least 1")


ASK_KINDS = {
    "tell_me": {"en": "Tell me", "ar": "قل لي"},
    "give_access": {"en": "Give me access to", "ar": "أعطني وصول إلى"},
    "look_at": {"en": "Look at", "ar": "شوف"},
}


@dataclass(frozen=True)
class Ask:
    """One thing the engine needs: tell me / give me access to / look at."""

    kind: str
    text: str

    def __post_init__(self) -> None:
        if self.kind not in ASK_KINDS:
            raise ValueError(f"kind must be one of {', '.join(ASK_KINDS)}")


@dataclass(frozen=True)
class Skill:
    name: str
    topic: str
    asks: Sequence[Ask] = ()


@dataclass(frozen=True)
class Prediction:
    id: str
    topic: str
    question: str
    guess: str | None
    asked_on: str


@dataclass(frozen=True)
class Miss:
    """For the orchestrator: what the engine got wrong, so the right block can be updated."""

    topic: str
    question: str
    guess: str | None
    actual: str


@dataclass(frozen=True)
class Outcome:
    hit: bool
    unlocked_now: bool = False
    miss: Miss | None = None
    # A review-queue item (docs/blocks/auditor.md) after several misses in a row.
    audit_item: dict[str, Any] | None = None


@dataclass(frozen=True)
class Progress:
    skill: str
    topic: str
    unlocked: bool
    correct: int
    counted: int
    rules: Rules
    # Correct answers still needed if there are no more misses.
    missing: int
    asks: tuple[Ask, ...] = ()

    def text(self, lang: str = "en") -> str:
        if lang not in ("en", "ar"):
            raise ValueError("lang must be 'en' or 'ar'")
        r = self.rules
        if self.unlocked:
            return f"{self.skill}: open." if lang == "en" else f"{self.skill}: مفتوحة."
        if lang == "en":
            lines = [
                f"{self.skill}: {self.correct} correct out of {self.counted} "
                f"(opens at {r.correct_needed} of {r.out_of} within {r.days} days). "
                f"Correct predictions still needed: {self.missing}."
            ]
            intro = "This helps me get there:"
        else:
            lines = [
                f"{self.skill}: {self.correct} صحيحة من {self.counted} "
                f"(تفتح عند {r.correct_needed} من {r.out_of} خلال {r.days} يوم). "
                f"التوقعات الصحيحة الباقية: {self.missing}."
            ]
            intro = "هذا يساعدني أوصل:"
        if self.asks:
            lines.append(intro)
            lines += [
                f"{i}. {ASK_KINDS[a.kind][lang]}: {a.text}" for i, a in enumerate(self.asks, 1)
            ]
        return "\n".join(lines)


@dataclass(frozen=True)
class Step:
    advice_id: str
    advice: str
    text: str
    number: int
    total: int


def same_answer(guess: str, actual: str) -> bool:
    """Default match: same words, ignoring case, punctuation and Arabic diacritics.

    Strict on purpose. It can miss a hit that was worded differently, but it
    never opens a skill on a loose match. Pass your own `match` for free text.
    """

    def words(text: str) -> list[str]:
        text = unicodedata.normalize("NFKD", text).casefold()
        kept = (
            " " if unicodedata.category(c)[0] in "PZC" else c
            for c in text
            if unicodedata.category(c) != "Mn"
        )
        return "".join(kept).split()

    return bool(words(guess)) and words(guess) == words(actual)


class Predictions:
    """Works on a MemoryStore, so everything here is encrypted and exported with it."""

    def __init__(
        self,
        store: MemoryStore,
        guess: Guess,
        *,
        skills: Sequence[Skill] = (),
        rules: Rules = Rules(),
        match: Match = same_answer,
        today: Callable[[], dt.date] = dt.date.today,
    ):
        self._store = store
        self._guess = guess
        self._skills = tuple(skills)
        self._rules = rules
        self._match = match
        self._today = today

    # --- predict and score ---------------------------------------------

    def predict(self, topic: str, question: str) -> Prediction:
        """Guess the answer and log it. Call this before the user answers.

        One open question per topic. Asking the same one again returns the first
        guess, so a guess can't be improved. A different question closes the
        open one as unanswered, which is not scored.
        """
        if not topic.strip() or not question.strip():
            raise ValueError("topic and question must not be empty")
        state = self._load()
        open_item = _open(state, topic)
        if open_item and open_item["question"] == question:
            return _prediction(open_item)

        guess = self._guess(topic, question, self._store.list(topic))
        if open_item:
            open_item["unanswered"] = True
        item = {
            "id": str(uuid.uuid4()),
            "topic": topic,
            "question": question,
            "guess": guess or None,
            "asked_on": self._today().isoformat(),
        }
        state["log"].append(item)
        self._store.set_state(STATE, state)
        return _prediction(item)

    def record(self, topic: str, actual: str) -> Outcome:
        """Score the open prediction against what the user really said.

        Raises LookupError if nothing was predicted first. "I don't know"
        counts as not correct, so skipping hard questions can't raise the score.
        """
        if not actual.strip():
            raise ValueError("actual must not be empty")
        state = self._load()
        item = _open(state, topic)
        if item is None:
            raise LookupError(f"no open prediction for topic {topic!r}")

        guess = item["guess"]
        hit = guess is not None and bool(self._match(guess, actual))
        today = self._today().isoformat()
        item.update(actual=actual, hit=hit, date=today)

        unlocked_now = False
        if topic not in state["unlocked"]:
            correct = sum(self._window(state, topic))
            if correct >= self._rules.correct_needed:
                state["unlocked"][topic] = today
                unlocked_now = True
        self._store.set_state(STATE, state)

        if hit:
            return Outcome(hit=True, unlocked_now=unlocked_now)
        return Outcome(
            hit=False,
            unlocked_now=unlocked_now,
            miss=Miss(topic, item["question"], guess, actual),
            audit_item=self._repeated_miss(state, item),
        )

    def is_unlocked(self, topic: str) -> bool:
        """Has accuracy opened this topic? An opened skill stays open.

        This is not consent: sensitive skills still need the user's separate yes.
        """
        return topic in self._load()["unlocked"]

    def progress(self) -> list[Progress]:
        """Where each skill stands. Open skills last, closest to opening first."""
        state = self._load()
        answered = {i["question"] for i in state["log"] if "hit" in i}
        result = []
        for skill in self._skills:
            unlocked = skill.topic in state["unlocked"]
            window = self._window(state, skill.topic)
            asks = () if unlocked else [a for a in skill.asks if a.text not in answered][:3]
            result.append(
                Progress(
                    skill=skill.name,
                    topic=skill.topic,
                    unlocked=unlocked,
                    correct=sum(window),
                    counted=len(window),
                    rules=self._rules,
                    missing=0 if unlocked else self._missing(window),
                    asks=tuple(asks),
                )
            )
        return sorted(result, key=lambda p: (p.unlocked, p.missing))

    def log(self, topic: str | None = None) -> list[dict[str, Any]]:
        """Everything predicted so far. The user can always see it."""
        return [i for i in self._load()["log"] if topic is None or i["topic"] == topic]

    def forget_topic(self, topic: str) -> None:
        """Delete a topic's predictions and close its skill again. It has to be earned anew."""
        state = self._load()
        state["log"] = [i for i in state["log"] if i["topic"] != topic]
        state["unlocked"].pop(topic, None)
        self._store.set_state(STATE, state)

    # --- agreed advice -------------------------------------------------

    def agree(self, advice: str, steps: Sequence[str], *, source: str = "conversation") -> Entry:
        """Save advice the user said yes to, with its small steps in order.

        Only call this after the user agreed. The advice itself goes to the
        agreed_advice memory block.
        """
        steps = [steps] if isinstance(steps, str) else list(steps)
        if not steps or not all(s.strip() for s in steps):
            raise ValueError("give at least one step, and no empty ones")
        entry = self._store.add(
            ADVICE_BLOCK,
            advice,
            source=source,
            origin="stated",
            stability="stable",
            date=self._today().isoformat(),
        )
        state = self._load()
        state["plans"].append({"advice_id": entry["id"], "steps": steps, "done": 0})
        self._store.set_state(STATE, state)
        return entry

    def next_step(self) -> Step | None:
        """One small step: the next one from the oldest unfinished advice."""
        advice = {e["id"]: e["content"] for e in self._store.list(ADVICE_BLOCK)}
        for plan in self._load()["plans"]:
            done, steps = plan["done"], plan["steps"]
            if done < len(steps):
                key = plan["advice_id"]
                return Step(key, advice[key], steps[done], done + 1, len(steps))
        return None

    def finish_step(self, step: Step) -> None:
        """Mark a step from `next_step()` as done. Marking it twice changes nothing."""
        state = self._load()
        for plan in state["plans"]:
            if plan["advice_id"] == step.advice_id:
                if plan["done"] == step.number - 1:
                    plan["done"] = step.number
                    self._store.set_state(STATE, state)
                return
        raise LookupError("this advice no longer exists")

    def forget_advice(self, advice_id: str) -> None:
        """Delete agreed advice and its steps."""
        if advice_id not in {e["id"] for e in self._store.list(ADVICE_BLOCK)}:
            raise KeyError(advice_id)
        self._store.delete(advice_id)
        self._store.set_state(STATE, self._load())

    # --- inside --------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        state = {"log": [], "unlocked": {}, "plans": [], **self._store.get_state(STATE)}
        # Advice deleted straight from memory takes its steps with it.
        known = {e["id"] for e in self._store.list(ADVICE_BLOCK)}
        state["plans"] = [p for p in state["plans"] if p["advice_id"] in known]
        return state

    def _window(self, state: dict[str, Any], topic: str) -> list[bool]:
        """Hit or miss of the last results that still count, oldest first."""
        today = self._today()
        hits = [
            i["hit"]
            for i in state["log"]
            if i["topic"] == topic
            and "hit" in i
            and 0 <= (today - dt.date.fromisoformat(i["date"])).days <= self._rules.days
        ]
        return hits[-self._rules.out_of :]

    def _missing(self, window: list[bool]) -> int:
        window, count = list(window), 0
        while sum(window[-self._rules.out_of :]) < self._rules.correct_needed:
            window.append(True)
            count += 1
        return count

    def _repeated_miss(self, state: dict[str, Any], last: dict[str, Any]) -> dict[str, Any] | None:
        in_a_row = 0
        for item in reversed(state["log"]):
            if item["topic"] != last["topic"] or "hit" not in item:
                continue
            if item["hit"]:
                break
            in_a_row += 1
        if in_a_row < self._rules.misses_to_flag:
            return None
        return {
            "type": "repeated_miss",
            "block": last["topic"],
            "old": last["guess"],
            "new": last["actual"],
            "question_for_user": {
                "en": f"I got {in_a_row} in a row wrong about {last['topic']}. What changed?",
                "ar": f"أخطأت {in_a_row} مرات متتالية في موضوع {last['topic']}. إيش تغيّر؟",
            },
            "created": last["date"],
        }


def _open(state: dict[str, Any], topic: str) -> dict[str, Any] | None:
    for item in reversed(state["log"]):
        if item["topic"] == topic:
            return None if "hit" in item or item.get("unanswered") else item
    return None


def _prediction(item: dict[str, Any]) -> Prediction:
    return Prediction(item["id"], item["topic"], item["question"], item["guess"], item["asked_on"])
