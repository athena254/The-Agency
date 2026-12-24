# The Agency agent roles

## Delegation hierarchy

Butler: The owner-facing gateway for conversation, triage, routing, and reporting.

Domain Agent: The manager for an owner-defined area of work, such as Coding, Personal, Work, Business, or Research. A Domain Agent owns assignments within that area and coordinates its Specialized Agents.

Specialized Agent: A durable agent with a defined specialty and one owning Domain Agent. Examples under Coding include Full-stack Developer, Backend Engineer, Frontend Engineer, DevOps Engineer, and Bug Hunter.

Subagent: A short-lived specialist created by a Specialized Agent for a specific assignment. Its result goes back to the requesting Specialized Agent.

## Forge

Blacksmith: Forge's manager for work orders, assignments, attempts, and evidence.

Striker: An external worker assigned by Blacksmith to a specific Forge work order or attempt.

Apprentice: An internal Forge worker assigned by Blacksmith, with duties bounded by its approved capabilities.

## Supporting terms

Agent Blueprint: A versioned definition of an agent's purpose, role, and pinned capabilities. Issuing an identity requires an approved blueprint.

Skill: A versioned capability for a defined activity. A skill can provide instructions or a trusted operation, with declared requirements and provenance.

Mission: An owner-defined outcome with success criteria, scope, resource limits,
and an end or review condition. A mission can span several domains.

Team or department: A grouping of existing roles around an outcome or domain.
A title such as research director describes an assignment and grants no authority.

Agent Factory: The part of The Agency that manages versioned agent blueprints
and their evaluation and approval. Forge handles software work.

Standing authority: An owner's explicit permission for specified actions within
defined limits and a validity period. It can be revoked and remains subject to
kernel policy and mandatory approval gates.
