"""Forge — Agency-native software factory.

v1: read-only patch inspection gate (bounded, non-executing).
v2: static security scan + bounded isolated test runner + composed pipeline.
"""

from __future__ import annotations

from agency.forge.adapter_manifest import (
    AdapterManifest,
    load_adapter,
    validate_adapter,
    write_adapter,
)
from agency.forge.adoption import (
    AdapterDraft,
    detect_revival_mode,
    inspect_repository,
)
from agency.forge.apprentice import (
    build_apprentice_llm,
    detect_apprentice_language,
    run_apprentice,
)
from agency.forge.audit_replay import (
    AuditReplayReport,
    ReplayTaskResult,
    run_audit_replay,
)
from agency.forge.backlog import (
    MAX_ITEMS as MAX_BACKLOG_ITEMS,
)
from agency.forge.backlog import (
    BacklogItem,
    BacklogReport,
    BacklogStore,
    slice_prd,
)
from agency.forge.coding_agent import (
    MAX_EDITS,
    CodingAgentReport,
    CodingAgentStore,
    run_coding_agent,
)
from agency.forge.coding_router import (
    APPRENTICE,
    AUTO,
    BOUNDED,
    STRIKER,
    CodingRouter,
    CodingTask,
    default_backends,
)
from agency.forge.cost import (
    CostEntry,
    CostReport,
    CostStore,
    record_cost,
)
from agency.forge.critic_providers import (
    CRITIC_FAMILIES_ENV,
    SECOND_CRITIC_UNAVAILABLE,
    CriticUnavailableError,
    LiveCriticSpec,
    build_live_critics,
    configured_critic_families,
    resolve_critic_specs,
    verdict_from_text,
)
from agency.forge.deployment import (
    CANONICAL_STEPS,
    DeploymentPlan,
    DeploymentStepResult,
    execute_deployment_step,
    plan_deployment,
)
from agency.forge.diff import (
    DiffBundle,
    build_diff_bundle,
    delta_paths,
    head_sha,
)
from agency.forge.evidence import (
    EvidenceReport,
    EvidenceStore,
    capture_evidence,
)
from agency.forge.external_agent import (
    ExternalAgentReport,
    ExternalAgentStore,
    TokenUsage,
    parse_token_usage,
    run_external_agent,
)
from agency.forge.fleet import FleetRunner, is_infrastructure_failure
from agency.forge.generate import GenerateReport, generate_app
from agency.forge.governance import MAX_FIELD_CHARS, make_decision_id
from agency.forge.holdout import (
    HoldoutReport,
    HoldoutScenario,
    HoldoutScenarioResult,
    HoldoutStore,
    run_holdout,
)
from agency.forge.inspection import (
    CAVEATS,
    MAX_FILE_BYTES,
    MAX_FILES,
    FileRecord,
    InspectChangesResult,
    InspectionReport,
    InspectionStore,
    RejectedRecord,
    inspect_changes,
)
from agency.forge.merge_queue import (
    MergePlan,
    MergeQueueEntry,
    MergeQueueReport,
    MergeQueueStore,
    evaluate_merge,
)
from agency.forge.metrics import (
    ForgeMetrics,
    compute_metrics,
    format_metrics,
)
from agency.forge.pipeline import (
    ForgePipelineReport,
    ForgePipelineStore,
    run_pipeline,
)
from agency.forge.prompt_params import (
    AVAILABILITY_PROMPT_ID,
    REA_TOOL_PARAM_NAMES,
    forge_tool_params,
    rea_prompt_params,
)
from agency.forge.review_loop import (
    CAVEATS as REVIEW_LOOP_CAVEATS,
)
from agency.forge.review_loop import (
    LoopRound,
    ReviewLoopReport,
    run_bounded_review_loop,
)
from agency.forge.reviewer import (
    MAX_ROUNDS,
    ReviewFinding,
    ReviewReport,
    ReviewStore,
    run_review,
)
from agency.forge.rollback_plan import (
    RollbackPlan,
    load_rollback_plan,
    mark_rehearsed,
    validate_rollback_plan,
)
from agency.forge.scheduler import (
    MAX_COMMAND_CHARS,
    MAX_SCHEDULE_CHARS,
    SchedulerConfig,
    SchedulerReport,
    SchedulerStore,
    generate_timer,
)
from agency.forge.security_audit import (
    AuditPhaseResult,
    SecurityAuditReport,
    run_security_audit,
)
from agency.forge.security_scan import (
    SECURITY_BASELINE_ENV,
    SecurityFinding,
    SecurityReport,
    finding_fingerprint,
    scan_changes,
)
from agency.forge.ship import ShipReport, ship_branch
from agency.forge.slo_halts import HaltDecision, SLOPolicy, evaluate_slo_halts
from agency.forge.smoke import SmokeReport, smoke_app
from agency.forge.spec_gate import SpecBundle, check_spec_gate
from agency.forge.spec_plan import PlanBundle, TaskWave, read_task_waves
from agency.forge.test_runner import TestReport, build_test_command, detect_language, run_tests
from agency.forge.tool_catalog import (
    CATALOG,
    ToolSpec,
    available_tools,
    get_tool,
    install_hint,
    is_available,
    list_tools,
    missing_tools,
)
from agency.forge.trigger_runner import TriggerDecision, evaluate_trigger
from agency.forge.worktree import WorktreeError, WorktreeInfo, create_worktree, remove_worktree

__all__ = [
    "APPRENTICE",
    "AUTO",
    "AVAILABILITY_PROMPT_ID",
    "BOUNDED",
    "CANONICAL_STEPS",
    "CATALOG",
    "CAVEATS",
    "CRITIC_FAMILIES_ENV",
    "MAX_BACKLOG_ITEMS",
    "MAX_COMMAND_CHARS",
    "MAX_EDITS",
    "MAX_FIELD_CHARS",
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "MAX_ROUNDS",
    "MAX_SCHEDULE_CHARS",
    "REA_TOOL_PARAM_NAMES",
    "REVIEW_LOOP_CAVEATS",
    "SECOND_CRITIC_UNAVAILABLE",
    "SECURITY_BASELINE_ENV",
    "STRIKER",
    "AdapterDraft",
    "AdapterManifest",
    "AuditPhaseResult",
    "AuditReplayReport",
    "BacklogItem",
    "BacklogReport",
    "BacklogStore",
    "CodingAgentReport",
    "CodingAgentStore",
    "CodingRouter",
    "CodingTask",
    "CostEntry",
    "CostReport",
    "CostStore",
    "CriticUnavailableError",
    "DeploymentPlan",
    "DeploymentStepResult",
    "DiffBundle",
    "EvidenceReport",
    "EvidenceStore",
    "ExternalAgentReport",
    "ExternalAgentStore",
    "FileRecord",
    "FleetRunner",
    "ForgeMetrics",
    "ForgePipelineReport",
    "ForgePipelineStore",
    "GenerateReport",
    "HaltDecision",
    "HoldoutReport",
    "HoldoutScenario",
    "HoldoutScenarioResult",
    "HoldoutStore",
    "InspectChangesResult",
    "InspectionReport",
    "InspectionStore",
    "LiveCriticSpec",
    "LoopRound",
    "MergePlan",
    "MergeQueueEntry",
    "MergeQueueReport",
    "MergeQueueStore",
    "PlanBundle",
    "RejectedRecord",
    "ReplayTaskResult",
    "ReviewFinding",
    "ReviewLoopReport",
    "ReviewReport",
    "ReviewStore",
    "RollbackPlan",
    "SLOPolicy",
    "SchedulerConfig",
    "SchedulerReport",
    "SchedulerStore",
    "SecurityAuditReport",
    "SecurityFinding",
    "SecurityReport",
    "ShipReport",
    "SmokeReport",
    "SpecBundle",
    "TaskWave",
    "TestReport",
    "TokenUsage",
    "ToolSpec",
    "TriggerDecision",
    "WorktreeError",
    "WorktreeInfo",
    "available_tools",
    "build_apprentice_llm",
    "build_diff_bundle",
    "build_live_critics",
    "build_test_command",
    "capture_evidence",
    "check_spec_gate",
    "compute_metrics",
    "configured_critic_families",
    "create_worktree",
    "default_backends",
    "delta_paths",
    "detect_apprentice_language",
    "detect_language",
    "detect_revival_mode",
    "evaluate_merge",
    "evaluate_slo_halts",
    "evaluate_trigger",
    "execute_deployment_step",
    "finding_fingerprint",
    "forge_tool_params",
    "format_metrics",
    "generate_app",
    "generate_timer",
    "get_tool",
    "head_sha",
    "inspect_changes",
    "inspect_repository",
    "install_hint",
    "is_available",
    "is_infrastructure_failure",
    "list_tools",
    "load_adapter",
    "load_rollback_plan",
    "make_decision_id",
    "mark_rehearsed",
    "missing_tools",
    "parse_token_usage",
    "plan_deployment",
    "rea_prompt_params",
    "read_task_waves",
    "record_cost",
    "remove_worktree",
    "resolve_critic_specs",
    "run_apprentice",
    "run_audit_replay",
    "run_bounded_review_loop",
    "run_coding_agent",
    "run_external_agent",
    "run_holdout",
    "run_pipeline",
    "run_review",
    "run_security_audit",
    "run_tests",
    "scan_changes",
    "ship_branch",
    "slice_prd",
    "smoke_app",
    "validate_adapter",
    "validate_rollback_plan",
    "verdict_from_text",
    "write_adapter",
]
