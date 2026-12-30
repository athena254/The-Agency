# MISSION.md — The Agency

## What The Agency is

The Agency aims to be an autonomous AI organization that can assemble and
manage a workforce for digital work in any domain. The owner sets the
objective and the limits. The Agency decides how to divide the work, equips
the team, checks results, and brings consequential decisions back to the owner.
A domain becomes usable when the team has the knowledge, tools, permissions,
and means to verify its work.

Each installation runs on one machine only, including production. In the
[approved design](docs/SPEC_SINGLE_HOST_LATTICE_MILESTONE.md), peers share
decision-making on that computer. Four local validators use loopback and
separate keys and stores. Under the [owner decisions](docs/OWNER_DECISIONS_D01_D05.md),
three validator approvals cannot replace a missing affected consumer's input.
The [migration plan](docs/plans/2026-12-29-lattice-decentralization.md)
tracks the transition from current Butler routing and orchestrator tracking.

## How a mission should run

1. **Agree on the outcome.** Butler captures what success means, the deadline
   or review schedule, spending limits, permitted actions, and when to stop.
   It relays questions to the owner and cannot vote or authorize work.
2. **Assemble the team.** Lattice peers select the appropriate Domain
   Agent. For work spanning domains, identify one temporary lead and record each
   handoff. Reuse qualified Specialized Agents first. If expertise is missing,
   the Agent Factory can propose a versioned blueprint, test it on representative
   tasks, and seek approval before issuing an identity. A Specialized Agent
   can delegate a bounded assignment to a short-lived Subagent.
3. **Equip and coordinate.** Give each worker only the approved tools, data,
   and budget its assignment needs. Peers record dependencies so replaceable
   workers can run independent tasks in parallel. A missing capability is a reason to
   request help or propose a tool, never permission to expand access.
4. **Keep work moving.** Save progress so work can resume after interruption.
   Check whether an external action took effect before retrying. If the
   outcome is uncertain, pause that action, continue independent authorized
   work, and tell the owner what decision would unblock the team.
5. **Verify and report.** Check results against the agreed criteria. Use
   independent review for consequential claims. Butler summarizes outcomes,
   evidence, costs, uncertainties, and decisions. The owner can inspect,
   redirect, pause, or cancel work at any time.
6. **Close or continue.** End temporary assignments and withdraw their access.
   Continue recurring work only while its mandate remains valid. Preserve
   decisions and lessons within the authorized workspace. Test proposed
   improvements before promoting them to shared skills or workflows.

These are product goals. Planning, execution, and verification are runtime
functions within the approved role hierarchy. The [glossary](GLOSSARY.md) defines each role. The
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

An owner asks, "Prepare a plan for an online electronics shop in Kenya with
KSh 100,000 in starting capital. Do not spend money or contact suppliers."

Research gathers dated public quotes. Business models inventory, delivery,
and a cash reserve. Coding prepares a private storefront preview. A reviewer
checks the totals and flags one expired quote. The team excludes that quote
from the recommendation and shows how the missing price affects the decision.
The capital figure is a planning constraint. It grants no spending authority.

By morning, Butler can show the owner a feasible plan or explain why the
numbers do not work. The owner can inspect sources, see the preview, and
decide whether to authorize outreach. No order, message, or launch occurs.

For software work, Forge applies the same principle. Blacksmith coordinates
Strikers and Apprentices. A change needs inspection, a security scan, tests,
scenario proof when available, and human approval to merge. The human retains
the release decision.

See the [target design](docs/SOURCE_CONSOLIDATED_BRIEF.md) and
[roadmap](docs/ROADMAP.md) for the engineering direction. Check
[current state](docs/CURRENT_STATE.md) for implementation evidence.
