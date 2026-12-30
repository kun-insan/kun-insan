# Predictions + unlock gate: how to use it

The engine guesses your answer before you give it, keeps score, and opens a skill once it has proven it knows you. Built for [task 02](../tasks/02-predictions-block.md) from [this spec](blocks/predictions.md).

```python
from kun_insan import Ask, MemoryStore, Predictions, Skill

store = MemoryStore.create("me.kunstore", passphrase="a long passphrase")

def guess(topic, question, memories):
    return "no"  # your model goes here; return None for "I don't know"

coach = Predictions(store, guess, skills=[
    Skill("Finance", "finance", [Ask("tell_me", "your monthly target")]),
])

coach.predict("finance", "Buy the new laptop now?")  # logged before the user answers
outcome = coach.record("finance", "No")              # outcome.hit is True

print(coach.progress()[0].text("en"))                # or "ar"
coach.is_unlocked("finance")                         # True at 8 of the last 10 within 14 days

coach.agree("Draft posts before publishing", ["Write tomorrow's post as a draft"])
coach.finish_step(coach.next_step())
```

## The rules it keeps
- **No scoring after the fact.** An answer with no guess logged first is refused, and a guess can't be changed.
- **"I don't know" counts as not correct,** so the engine can't raise its score by skipping hard questions.
- **8 correct are enough.** The skill opens as soon as there are 8 in the window, even before 10 answers.
- **An open skill stays open.** `forget_topic()` deletes the topic's results and closes it again.
- **It only suggests.** Misses come back in `outcome.miss` for the orchestrator. From three in a row, `outcome.audit_item` is ready for the auditor's queue.
- **Least data.** The guesser only gets the memory block with the same name as the topic.

## Good to know
- **No AI model is included.** You pass in the `guess` function.
- **Matching is strict by default:** same words, ignoring case, punctuation and Arabic diacritics. For free text, pass your own `match(guess, actual)`. A loose one makes the unlock worth less.
- **Unlocked is not consent.** Sensitive skills such as Feel AI still need the user's separate yes.
- Everything is saved in the memory store: encrypted, and included in exports.
