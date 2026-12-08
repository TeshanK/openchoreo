# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

This repo is a fork of `openchoreo/openchoreo`. Domain docs for this work live under `claude-docs/agent-memory/`, **not** the repo root, to keep them out of upstream-owned paths. Treat `claude-docs/agent-memory/` as the "root" wherever skills say "repo root".

## Before exploring, read these

- **`claude-docs/agent-memory/GLOSSARY.md`**
- **`claude-docs/agent-memory/docs/adr/`**: read ADRs that touch the area you're about to work in.

If any of these files don't exist, **proceed silently**. Don't flag their absence; don't suggest creating them upfront. The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) creates them lazily, at the paths above, when terms or decisions actually get resolved.

## File structure

Single-context:

```
claude-docs/agent-memory/
├── GLOSSARY.md
└── docs/adr/
    └── 0001-signatures-with-engineer-approved-lifecycle.md
```

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in `GLOSSARY.md`. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0007 (event-sourced orders), but worth reopening because…_
