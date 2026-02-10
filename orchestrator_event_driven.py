"""
Option 1 — Event-Driven Dispatch

Drop-in replacement for the polling-based orchestrator loop.
Each agent publishes a "done" event when it finishes; the orchestrator
subscribes and triggers the next phase automatically.

Benefits over polling:
  - More resilient to failures (events carry error context)
  - Naturally async — no busy-wait loop
  - Easy to add logging / webhooks / retries per-event
  - Phases can run on different machines if the event bus is networked

Usage:
  from orchestrator_event_driven import run
  run(task="Refactor authentication module")
"""

import json
import asyncio
from enum import Enum
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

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
)


# ─────────────────────────────────────────────────────────────────
# Event Types
# ─────────────────────────────────────────────────────────────────

@dataclass
class PhaseEvent:
    """Published when a phase finishes (or fails)."""
    phase: Phase
    status: str              # "success" | "failed" | "needs_retry"
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    result: dict = field(default_factory=dict)
    error: str | None = None


# ─────────────────────────────────────────────────────────────────
# In-Process Event Bus
# ─────────────────────────────────────────────────────────────────
# For production, swap this with Redis Pub/Sub, SQS, NATS, etc.

class EventBus:
    """Simple async event bus — publish/subscribe by event type."""

    def __init__(self):
        self._subscribers: dict[str, list[Callable]] = {}
        self._history: list[PhaseEvent] = []

    def subscribe(self, event_name: str, handler: Callable[[PhaseEvent], Awaitable[None]]):
        self._subscribers.setdefault(event_name, []).append(handler)

    async def publish(self, event_name: str, event: PhaseEvent):
        self._history.append(event)
        print(f"[EventBus] {event_name}: {event.phase.value} → {event.status}")
        for handler in self._subscribers.get(event_name, []):
            await handler(event)

    @property
    def history(self) -> list[PhaseEvent]:
        return list(self._history)


# ─────────────────────────────────────────────────────────────────
# Phase Runners (async)
# ─────────────────────────────────────────────────────────────────

async def _run_context(task: str, bus: EventBus):
    try:
        system_prompt = load_prompt(Phase.CONTEXT)
        user_message = f"""
        Task: {task}

        Explore the codebase and produce a context.json with:
        - Relevant files and their summaries
        - Dependencies
        - Existing patterns/conventions
        - Technical constraints
        - Scope boundaries

        Output ONLY valid JSON matching the ContextOutput schema.
        """
        result = call_agent(ModelTier.FAST, system_prompt, user_message)
        data = json.loads(result)
        write_memory(CONTEXT_FILE, data)
        await bus.publish("phase.done", PhaseEvent(Phase.CONTEXT, "success", result=data))
    except Exception as e:
        await bus.publish("phase.done", PhaseEvent(Phase.CONTEXT, "failed", error=str(e)))


async def _run_plan(bus: EventBus):
    try:
        context = read_memory(CONTEXT_FILE)
        if not context:
            raise RuntimeError("No context found")
        system_prompt = load_prompt(Phase.PLAN)
        user_message = f"""
        Context:
        {json.dumps(context, indent=2)}

        Create a detailed implementation plan with:
        - Ordered tasks with clear boundaries
        - Acceptance criteria for each task
        - Parallel execution groups
        - Risk assessment

        Output ONLY valid JSON matching the PlanOutput schema.
        """
        result = call_agent(ModelTier.POWERFUL, system_prompt, user_message)
        data = json.loads(result)
        write_memory(PLAN_FILE, data)
        git_checkpoint("plan-approved")
        await bus.publish("phase.done", PhaseEvent(Phase.PLAN, "success", result=data))
    except Exception as e:
        await bus.publish("phase.done", PhaseEvent(Phase.PLAN, "failed", error=str(e)))


async def _run_implement(bus: EventBus):
    plan = read_memory(PLAN_FILE)
    if not plan:
        await bus.publish("phase.done", PhaseEvent(Phase.IMPLEMENT, "failed", error="No plan found"))
        return

    lock_plan()
    try:
        context = read_memory(CONTEXT_FILE)
        system_prompt = load_prompt(Phase.IMPLEMENT)
        all_results = []

        for group_idx, task_ids in enumerate(plan.get("parallel_groups", [[]])):
            print(f"[EventDriven] Parallel group {group_idx + 1}: {task_ids}")

            # Truly parallel within a group
            async def _impl_task(tid: str) -> dict:
                task = next(t for t in plan["tasks"] if t["id"] == tid)
                user_message = f"""
                Context: {json.dumps(context, indent=2)}
                Your assigned task: {json.dumps(task, indent=2)}
                Implement this task. You may ONLY modify: {task.get("files_to_modify", [])}
                You may create: {task.get("files_to_create", [])}
                Output ONLY valid JSON matching the TaskResult schema.
                """
                r = call_agent(ModelTier.FAST, system_prompt, user_message)
                return json.loads(r)

            group_results = await asyncio.gather(*[_impl_task(tid) for tid in task_ids])
            all_results.extend(group_results)

        impl_report = {
            "timestamp": datetime.now().isoformat(),
            "results": all_results,
            "git_commit_sha": git_checkpoint("implementation-complete"),
        }
        write_memory(IMPL_FILE, impl_report)
        await bus.publish("phase.done", PhaseEvent(Phase.IMPLEMENT, "success", result=impl_report))
    except Exception as e:
        await bus.publish("phase.done", PhaseEvent(Phase.IMPLEMENT, "failed", error=str(e)))
    finally:
        unlock_plan()


async def _run_review(bus: EventBus):
    try:
        plan = read_memory(PLAN_FILE)
        impl_report = read_memory(IMPL_FILE)
        context = read_memory(CONTEXT_FILE)
        if not all([plan, impl_report, context]):
            raise RuntimeError("Missing prior phase outputs")

        system_prompt = load_prompt(Phase.REVIEW)
        user_message = f"""
        Original Context: {json.dumps(context, indent=2)}
        Approved Plan: {json.dumps(plan, indent=2)}
        Implementation Report: {json.dumps(impl_report, indent=2)}

        Review all changes. Output ONLY valid JSON matching the ReviewOutput schema.
        """
        result = call_agent(ModelTier.POWERFUL, system_prompt, user_message)
        data = json.loads(result)
        write_memory(REVIEW_FILE, data)
        await bus.publish("phase.done", PhaseEvent(Phase.REVIEW, "success", result=data))
    except Exception as e:
        await bus.publish("phase.done", PhaseEvent(Phase.REVIEW, "failed", error=str(e)))


# ─────────────────────────────────────────────────────────────────
# Workflow Wiring
# ─────────────────────────────────────────────────────────────────

async def _run_event_driven(task: str):
    """Wire phases together via events — no polling loop."""

    bus = EventBus()
    done = asyncio.Event()

    async def on_phase_done(event: PhaseEvent):
        if event.status == "failed":
            print(f"[EventDriven] Phase {event.phase.value} FAILED: {event.error}")
            done.set()
            return

        # Route to next phase based on which one just finished
        if event.phase == Phase.CONTEXT:
            await _run_plan(bus)

        elif event.phase == Phase.PLAN:
            await _run_implement(bus)

        elif event.phase == Phase.IMPLEMENT:
            await _run_review(bus)

        elif event.phase == Phase.REVIEW:
            action = event.result.get("recommended_action", "merge")
            if action == "merge":
                print("[EventDriven] Workflow complete — ready to merge!")
                done.set()
            elif action == "fix_and_re_review":
                IMPL_FILE.unlink(missing_ok=True)
                REVIEW_FILE.unlink(missing_ok=True)
                await _run_implement(bus)
            elif action == "re_plan":
                unlock_plan()
                PLAN_FILE.unlink(missing_ok=True)
                IMPL_FILE.unlink(missing_ok=True)
                REVIEW_FILE.unlink(missing_ok=True)
                await _run_plan(bus)
            else:
                print(f"[EventDriven] Escalated to human: {action}")
                done.set()

    bus.subscribe("phase.done", on_phase_done)

    ensure_memory_dir()

    # Kick off the first phase
    if is_stale(CONTEXT_FILE):
        await _run_context(task, bus)
    elif not PLAN_FILE.exists():
        await _run_plan(bus)
    elif not IMPL_FILE.exists():
        await _run_implement(bus)
    elif not REVIEW_FILE.exists():
        await _run_review(bus)
    else:
        print("[EventDriven] All phases already complete.")
        done.set()

    await done.wait()


def run(task: str):
    """Entry point — mirrors orchestrator.run() interface."""
    asyncio.run(_run_event_driven(task))


# ─────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Event-driven multi-agent orchestrator")
    parser.add_argument("--task", required=True, help="Task description for the agents")
    parser.add_argument("--reset", action="store_true", help="Clear all memory and start fresh")

    args = parser.parse_args()

    if args.reset:
        import shutil
        shutil.rmtree(MEMORY_DIR, ignore_errors=True)
        print("[EventDriven] Memory cleared")

    run(args.task)
