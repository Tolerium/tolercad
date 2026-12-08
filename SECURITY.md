# Security Policy

## Local privacy guarantees

TolerCAD (internal Python package `dana`) supports **local-first, air-gapped** CAD and manufacturing execution:

- Local runs via Ollama + FreeCAD keep all prompts, geometry, and exports on-machine with zero outbound calls.
- Machine-local artifacts (`execution_jail/`, `agent_workspace/`, `freecad_output/`, `exports/`, `logs/`, `.env`, `settings.json`, model weights) are gitignored and must not be committed.
- Mutating printer dispatches and sensitive actions go through explicit human-in-the-loop (HITL) approval gates and **fail closed** when unapproved.

Optional cloud providers and hosted demo surfaces are separate opt-in paths; treat API keys and tokens as secrets and never commit them.

## Supported versions

Security fixes are applied on the active `main` branch of this repository. If you are running a fork or an older commit, rebase or cherry-pick before filing a private report when possible.

## Reporting a vulnerability

**Please do not open a public GitHub issue for security vulnerabilities.**

Report privately so we can assess and patch before disclosure:

1. Prefer GitHub **[Private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing/privately-reporting-a-security-vulnerability)** on this repository (Security → Report a vulnerability), when enabled.
2. Otherwise contact the maintainers via the **Tolerium / tolercad** GitHub organization profile, with subject line `[TolerCAD security]`.

Include:

- Affected commit / tag
- Impact (confidentiality, integrity, availability; sandbox escape; HITL bypass; secret leakage)
- Minimal reproduction steps
- Whether a fix or workaround is already known

We will acknowledge actionable reports and coordinate a fix + disclosure timeline. Please give us a reasonable window before public discussion.
