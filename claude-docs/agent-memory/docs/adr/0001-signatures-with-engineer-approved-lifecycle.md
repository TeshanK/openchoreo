---
status: superseded by ADR-0002
---

# Memory stores Signatures with Occurrences; only engineers approve merges and staleness

Incident memory stores one **Signature** per distinct pairing of symptom and root cause, not one record per Investigation. Each Investigation adds an **Occurrence** (Incident + RCA report). An Occurrence joins an existing Signature automatically only when the Origin is the same and an LLM judges the root cause to be the same. Similar symptoms alone never decide a match, so decoys (the same alert with a different Origin) stay separate. Anything that rewrites history is a **Proposal** an engineer must approve: merging two Signatures, or marking one Stale. Nothing is deleted for being old, and rejected causes stay searchable as "don't conclude this". We chose this so that "it happened twice last month" is answered by one record, and so an agent can never quietly merge different failures or hide a valid one.

## Considered Options

- **One record per Investigation, never merged** (the first MVP plan): simplest, but repeats look like unrelated hits, and engineer feedback on one report doesn't reach its repeats.
- **Automatic merging after an LLM yes/no check, stale after 3 agent flags, deletion after 180 days** (the first full plan): no engineer work, but a wrong merge or expiry can't be seen or undone, and the agent would be curating its own evidence.

## Consequences

- Feedback is given on an Occurrence, because engineers review RCA reports: Correct and Reject *move* the Occurrence (to the matching or a new Signature, or to a Rejected Signature) instead of editing a Signature that other Occurrences still support. A Signature left with no Occurrences is removed.
- Unreviewed Signatures are searchable from the start, so memory helps before anyone reviews it. The cost is that hits must always be treated as hypotheses.
- Memory only grows unless engineers act on Proposals. Ranking by age was left out for now and can be added later.
