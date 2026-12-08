---
status: accepted
---

# Memory is a catalog of symptom + cause + Remediation Signatures, recorded only from engineer Outcomes

Incident memory is a catalog, not a log of Investigations: the RCA report already records each Investigation. Each **Signature** is one distinct combination of symptom, root cause and Remediation, kept whether it turned out right or wrong, with two separate engineer judgements: a **Cause verdict** (was the cause right for the symptom?) and a **Remediation result** (did the action work?). A Signature is recorded or updated only when an engineer gives an **Outcome** on an RCA report (Remediation applied or dismissed, cause confirmed or marked wrong), never at the end of an Investigation, and it lists the alerts and reports it came from. Manual RCAs from the portal assistant are recorded too, labelled manual and without an alert. We chose this so memory holds only what an engineer has acted on, so wrong causes and failed Remediations stay as explicit negative Hints instead of disappearing, and so per-Investigation data is not copied out of the RCA report. Merging Signatures and marking one Stale stay engineer-approved Proposals, as in ADR-0001.

Supersedes ADR-0001.

## Considered Options

- **Signatures with an Occurrence per Investigation, recorded when the Investigation ends** (ADR-0001): repeats grouped from the first run, but each Occurrence copied most of its RCA report, unreviewed agent conclusions entered memory, and "the cause was wrong" and "the Remediation didn't work" were folded into one Rejected status and a per-Remediation list.
- **One record per Investigation, never merged**: rejected in ADR-0001 for the same reasons; the RCA report already is that record.

## Consequences

- Memory is empty until engineers act on reports, and learns only from Incidents someone reviewed. An RCA nobody acts on teaches it nothing.
- Recording leaves the agent run: it happens where Outcomes arrive (report action updates and memory endpoints). During an Investigation the agent only searches memory and records Hints.
- One table holds the catalog. A cause that recurs with different Remediations, or under different symptoms, is several Signatures; search groups them when showing a cause.
- The Remediation result is set later than the Outcome that recorded the Remediation, by an engineer, once the effect is known.
