# Incident Memory

Long-term memory of past failures for OpenChoreo agents, so an investigation can start from what was learned before. The SRE agent records into it; the SRE agent and the portal assistant read from it.

## Language

**Incident**:
The observer's record of one fired alert, with its own triggered/acknowledged/resolved lifecycle. Never used for the memory record.
_Avoid_: using "incident" for anything stored in memory

**Investigation**:
One SRE agent run on an Incident, ending in an RCA report.
_Avoid_: analysis, run (in prose)

**Signature**:
The unit of memory: one distinct pairing of a symptom and a root cause. A different symptom or a different cause is a different Signature, never forced into an existing one.
_Avoid_: memory entry, past incident, known issue, pattern

**Origin**:
The component or Resource where a root cause lives, as opposed to the alerting component that only shows the symptom. Two Investigations share a Signature only when they have the same Origin and the same root cause.
_Avoid_: affected component, culprit

**Proposal**:
A change to memory that an agent suggests and an engineer must approve before it affects search, such as merging Signatures or marking one stale. Never crosses projects.
_Avoid_: suggestion, pending change

**Occurrence**:
One time a Signature happened: links one Incident and its Investigation's RCA report to the Signature.
_Avoid_: duplicate, instance

**Remediation**:
An action taken or recommended for a Signature, with a result (worked / didn't work / unknown) that only an engineer sets.
_Avoid_: fix, recommendation (when meaning the stored action)

**Unreviewed**:
The status of a Signature none of whose Occurrences an engineer has confirmed. Still returned by search, ranked below Confirmed.
_Avoid_: auto, pending

**Confirmed**:
The status of a Signature with at least one Occurrence an engineer confirmed.
_Avoid_: verified, approved

**Rejected**:
The status of a Signature whose cause engineers ruled out. Still returned by search, but only as a cause not to conclude without new evidence. Distinct from a Remediation that didn't work.
_Avoid_: invalid, wrong, deleted

**Stale**:
The status of a Signature whose Origin or configuration no longer exists, set only by an approved Proposal. Left out of search; becomes current again when a new Occurrence attaches.
_Avoid_: expired, outdated

**Project scope**:
Memory is read, searched and changed within exactly one OpenChoreo project at a time; nothing crosses projects.
