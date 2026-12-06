# MISSION.md — The Agency

## What The Agency is

A governed multi-agent execution system. The owner talks to Butler, which routes
work to Domain Agents for areas such as Coding, Personal, Work, Business, and
Research. Each Domain Agent coordinates its Specialized Agents. A Specialized
Agent can create a short-lived Subagent for a specific assignment. Forge has its
own worker hierarchy with Blacksmith managing Strikers and Apprentices.

These are the approved role types. Planning, execution, and verification are
runtime functions. The [glossary](GLOSSARY.md) defines each role. The
[Agent Factory enforcement plan](docs/plans/2026-11-29-agent-hierarchy-and-skill-loading.md)
tracks the work needed to enforce the hierarchy in the current implementation.
Lattice coordination, memory, policy, audit, sandbox, and the registries support
these execution paths.

Canonical direction: `docs/SOURCE_CONSOLIDATED_BRIEF.md` and
`docs/SPEC_AGENCY_CORE_RECONCILIATION.md`. Status words are coarse
(Exists / Partial / Planned / Missing). Nothing here is production-ready.

## What The Agency must NEVER become

An agent uses this out-of-scope list to recognise drift: a plausible,
well-argued, easy request can still be drift. Strike any items that are wrong.
Propose more.

1. A general-purpose chatbot or assistant product. The Agency is an execution
   system.
2. A replacement for ATHENA. ATHENA is a separate peer platform. No Agency
   core capability depends on it, and no Agency feature may require ATHENA.
3. An autonomous agent that acts without a human-defined intent or mission.
   Agents execute scoped tasks. They do not set their own goals.
4. A system that bypasses audit, policy, or sandbox. Every state change goes
   through the kernel (FindingLifecycle etc.).
5. A monolith that absorbs every adjacent prototype (dark_factory, ghost
   factories, free-program experiments). Those stay separate unless explicitly
   promoted via spec.
6. A production-hardened security boundary. Isolation guarantees have not been
   audited. Do not claim or imply that they have been.
7. A feature that ships without evidence. No change merges without inspection
   gate + tests + (eventually) scenario proof.
8. A second source of truth for workflows/agents. Versioned registries are
   canonical. Ad-hoc registration is drift.

## Success looks like

- A human files an issue or supplies a PRD.
- The factory checks it against this mission. It then plans, builds, and proves
  the work, and merges it with human approval.
- Every merge carries evidence: inspection report, security scan, test run,
  and (when available) scenario proof.
