"""
Option 2 — Human-in-the-Loop Gates

Drop-in replacement for the standard orchestrator loop.
Before implementation starts, the approved plan is surfaced for
human review.  The human can approve, edit, or reject.

Benefits:
  - Cheap insurance against bad plans burning tokens
  - Lets a human narrow scope before expensive impl runs
  - Optional — pass --auto-approve to skip the gate

Usage:
  python orchestrator_hitl.py --task "Refactor authentication module"
  python orchestrator_hitl.py --task "..." --auto-approve   # skip gate
"""

import json
import sys
from pathlib import Path
from datetime import datetime

# Re-use core pieces from the main orchestrator
from orchestrator import (
    Phase,
    ModelTier,
    MEMORY_DIR,
    CONTEXT_FILE,
    PLAN_FILE,
    IMPL_FILE,
    REVIEW_FILE,
    ensure_memory_dir,
    read_memory,
    write_memory,
    is_stale,
    lock_plan,
    unlock_plan,
    call_agent,
    load_prompt,
    git_checkpoint,
    determine_next_phase,
    run_context_phase,
    run_plan_phase,
    run_implement_phase,
    run_review_phase,
)


# ─────────────────────────────────────────────────────────────────
# Plan Approval Gate
# ─────────────────────────────────────────────────────────────────

def _format_plan_summary(plan: dict) -> str:
    """Pretty-print the plan for human review."""
    lines = []
    lines.append(f"\n{'='*60}")
    lines.append("  PLAN REVIEW GATE")
    lines.append(f"{'='*60}")
    lines.append(f"\nApproach: {plan.get('approach_summary', 'N/A')}")
    lines.append(f"Version:  {plan.get('plan_version', '?')}")

    risks = plan.get("risks", [])
    if risks:
        lines.append(f"\nRisks ({len(risks)}):")
        for r in risks:
            lines.append(f"  ⚠  {r}")

    tasks = plan.get("tasks", [])
    groups = plan.get("parallel_groups", [])
    lines.append(f"\nTasks ({len(tasks)}) in {len(groups)} parallel group(s):")
    lines.append(f"{'─'*60}")

    for task in tasks:
        complexity = task.get("estimated_complexity", "?")
        badge = {"trivial": "○", "simple": "◔", "moderate": "◑", "complex": "●"}.get(complexity, "?")
        lines.append(f"  [{task['id']}] {badge} {task['title']}  ({complexity})")
        for f in task.get("files_to_modify", []):
            lines.append(f"        modify  {f}")
        for f in task.get("files_to_create", []):
            lines.append(f"        create  {f}")
        criteria = task.get("acceptance_criteria", [])
        if criteria:
            for c in criteria:
                lines.append(f"        ✓ {c}")
        lines.append("")

    lines.append(f"{'─'*60}")
    lines.append("Parallel execution order:")
    for i, group in enumerate(groups, 1):
        lines.append(f"  Group {i}: {', '.join(group)}")

    lines.append(f"\n{'='*60}")
    return "\n".join(lines)


def approve_plan(plan: dict) -> str:
    """
    Surface the plan to the human and wait for a decision.

    Returns:
      "approve"  — proceed to implementation
      "edit"     — human will edit plan.json manually, then re-run
      "reject"   — abort the workflow
    """
    print(_format_plan_summary(plan))

    while True:
        print("\nOptions:")
        print("  [a] Approve — proceed to implementation")
        print("  [e] Edit    — I'll edit plan.json manually, then re-run")
        print("  [r] Reject  — abort this workflow")
        print("  [v] View    — print the full raw JSON")

        choice = input("\nYour choice (a/e/r/v): ").strip().lower()

        if choice == "a":
            return "approve"
        elif choice == "e":
            return "edit"
        elif choice == "r":
            return "reject"
        elif choice == "v":
            print(json.dumps(plan, indent=2))
        else:
            print("Invalid choice. Try again.")


# ─────────────────────────────────────────────────────────────────
# Main Loop with Gate
# ─────────────────────────────────────────────────────────────────

def run(task: str | None = None, auto_approve: bool = False):
    """Orchestrator loop with a human gate after planning."""

    ensure_memory_dir()

    while True:
        phase = determine_next_phase()
        print(f"\n{'='*60}")
        print(f"[Orchestrator-HITL] Current phase: {phase.value}")
        print(f"{'='*60}\n")

        if phase == Phase.DONE:
            print("[Orchestrator-HITL] Workflow complete!")
            break

        if phase == Phase.CONTEXT:
            if not task:
                raise ValueError("Task required for context phase")
            run_context_phase(task)

        elif phase == Phase.PLAN:
            run_plan_phase()

            # ── HUMAN GATE ──────────────────────────────────────
            plan = read_memory(PLAN_FILE)
            if not plan:
                raise RuntimeError("Plan phase produced no output")

            if auto_approve:
                print("[Orchestrator-HITL] Auto-approved (--auto-approve flag)")
            else:
                decision = approve_plan(plan)

                if decision == "reject":
                    print("[Orchestrator-HITL] Plan rejected. Aborting.")
                    sys.exit(1)

                elif decision == "edit":
                    print(f"[Orchestrator-HITL] Edit {PLAN_FILE} and re-run this command.")
                    sys.exit(0)

                # decision == "approve" → continue

            print("[Orchestrator-HITL] Plan approved — locking and proceeding.")

        elif phase == Phase.IMPLEMENT:
            run_implement_phase()

        elif phase == Phase.REVIEW:
            run_review_phase()


# ─────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Multi-agent orchestrator with human-in-the-loop plan approval"
    )
    parser.add_argument("--task", help="Task description for the agents")
    parser.add_argument(
        "--auto-approve",
        action="store_true",
        help="Skip the human approval gate (for CI / scripted runs)"
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear all memory and start fresh"
    )

    args = parser.parse_args()

    if args.reset:
        import shutil
        shutil.rmtree(MEMORY_DIR, ignore_errors=True)
        print("[Orchestrator-HITL] Memory cleared")

    run(args.task, auto_approve=args.auto_approve)
