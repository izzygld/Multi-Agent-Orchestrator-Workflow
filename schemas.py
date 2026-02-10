"""
Pydantic schemas defining the contracts between agents.
Each agent reads and writes structured data — no ambiguity.
"""

from pydantic import BaseModel, Field
from typing import Literal
from datetime import datetime


# ─────────────────────────────────────────────────────────────────
# Phase 1: Context Agent Output
# ─────────────────────────────────────────────────────────────────

class FileContext(BaseModel):
    path: str
    summary: str
    relevance: Literal["high", "medium", "low"]
    line_count: int


class DependencyInfo(BaseModel):
    name: str
    version: str | None
    usage: str


class ContextOutput(BaseModel):
    """Output from the context-gathering agent."""

    timestamp: datetime = Field(default_factory=datetime.now)
    task_description: str

    # Discovered context
    relevant_files: list[FileContext]
    dependencies: list[DependencyInfo]
    existing_patterns: list[str] = Field(
        description="Patterns/conventions already in the codebase"
    )
    constraints: list[str] = Field(
        description="Technical constraints discovered (e.g., 'must support Python 3.9+')"
    )

    # Scope boundaries
    files_in_scope: list[str]
    files_out_of_scope: list[str]


# ─────────────────────────────────────────────────────────────────
# Phase 2: Planner Agent Output
# ─────────────────────────────────────────────────────────────────

class PlanTask(BaseModel):
    id: str = Field(description="Unique task ID like 'T1', 'T2'")
    title: str
    description: str
    files_to_modify: list[str]
    files_to_create: list[str] = []
    depends_on: list[str] = Field(
        default=[],
        description="Task IDs this depends on — for ordering parallel work"
    )
    acceptance_criteria: list[str]
    estimated_complexity: Literal["trivial", "simple", "moderate", "complex"]


class PlanOutput(BaseModel):
    """Output from the planning agent."""

    timestamp: datetime = Field(default_factory=datetime.now)
    plan_version: int = 1

    # High-level strategy
    approach_summary: str
    risks: list[str]

    # Ordered tasks
    tasks: list[PlanTask]

    # Parallelization hints
    parallel_groups: list[list[str]] = Field(
        description="Groups of task IDs that can run in parallel"
    )


# ─────────────────────────────────────────────────────────────────
# Phase 3: Implementation Agent Output
# ─────────────────────────────────────────────────────────────────

class FileChange(BaseModel):
    path: str
    change_type: Literal["created", "modified", "deleted"]
    summary: str
    lines_added: int = 0
    lines_removed: int = 0


class TaskResult(BaseModel):
    task_id: str
    status: Literal["completed", "partial", "blocked", "failed"]
    changes: list[FileChange]
    notes: str = ""
    blockers: list[str] = []


class ImplOutput(BaseModel):
    """Output from an implementation agent."""

    timestamp: datetime = Field(default_factory=datetime.now)
    agent_id: str = Field(description="Which parallel agent ran this")

    results: list[TaskResult]
    git_commit_sha: str | None = None


# ─────────────────────────────────────────────────────────────────
# Phase 4: Review Agent Output
# ─────────────────────────────────────────────────────────────────

class ReviewIssue(BaseModel):
    severity: Literal["critical", "major", "minor", "suggestion"]
    file: str
    line: int | None = None
    description: str
    suggested_fix: str | None = None
    relates_to_task: str | None = Field(
        description="Task ID if this issue relates to plan drift"
    )


class ReviewOutput(BaseModel):
    """Output from the review agent."""

    timestamp: datetime = Field(default_factory=datetime.now)

    # Overall assessment
    verdict: Literal["approved", "needs_changes", "rejected"]
    summary: str

    # Detailed issues
    issues: list[ReviewIssue]

    # Plan adherence check
    plan_drift_detected: bool
    drift_details: str | None = None

    # What to do next
    recommended_action: Literal[
        "merge",
        "fix_and_re_review",
        "re_plan",
        "escalate_to_human"
    ]
