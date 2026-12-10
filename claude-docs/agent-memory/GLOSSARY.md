# Incident Memory

A catalog of failures engineers have dealt with in OpenChoreo projects: what was seen, what caused it, what was done about it, and whether each of those was right. The SRE agent searches it during an Investigation; the portal assistant reads it for engineers. It is not a log of Investigations: the RCA report is that record.

## Language

**Incident**:
The observer's record of one fired alert, with its own triggered/acknowledged/resolved lifecycle. Never used for the memory record.
_Avoid_: using "incident" for anything stored in memory

**Investigation**:
One SRE agent run, started by an Incident's alert or manually from the portal assistant, ending in an RCA report.
_Avoid_: analysis, run (in prose)

**Signature**:
The unit of memory: one distinct combination of a symptom, a root cause and a Remediation (or none), with a Cause verdict and a Remediation result. It lists the RCA reports it came from, whether started by an alert or manually.
_Avoid_: memory entry, catalog row, occurrence, past incident, known issue, pattern

**Origin**:
The component or Resource where a root cause lives, as opposed to the alerting component that only shows the symptom.
_Avoid_: affected component, culprit

**Remediation**:
An action an engineer applied or dismissed after an Investigation, usually one the RCA report recommended.
_Avoid_: fix, recommendation (when meaning the recorded action)

**Outcome**:
An engineer's decision on an RCA report: a Remediation applied, a Remediation dismissed, the root cause confirmed, or the root cause marked wrong. Every Outcome records or updates a Signature; nothing else does.
_Avoid_: feedback, review (as the trigger for recording)

**Cause verdict**:
Whether engineers judged a Signature's root cause right for its symptom: unreviewed, correct, incorrect, or disputed when its reports disagree. Derived from the cause Outcome each report listed on the Signature was given; a report's latest cause Outcome replaces its earlier one.
_Avoid_: status, confirmed/rejected (as Signature states)

**Remediation result**:
Whether a Signature's Remediation worked: unknown, worked or didn't work. Only an engineer sets it, after the Remediation has had time to take effect.
_Avoid_: fix result, outcome

**Hint**:
A Signature returned by memory search during an Investigation; a hypothesis to check, never evidence. A positive Hint points at a cause or Remediation to try; a negative Hint is a cause ruled out or a Remediation that didn't work.
_Avoid_: past incident, match, evidence

**Proposal**:
A change to memory that an agent suggests and an engineer must approve before it affects search: merging Signatures or marking one Stale. Never crosses projects.
_Avoid_: suggestion, pending change

**Stale**:
A Signature whose Origin or configuration no longer exists, set only by an approved Proposal. Left out of search; becomes current again when a new Outcome attaches to it.
_Avoid_: expired, outdated

**Project scope**:
Memory is read, searched and changed within exactly one OpenChoreo project at a time; nothing crosses projects.
