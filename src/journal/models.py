"""Journal event models: typed, append-only, lossless JSON records.

Design principles:
  - The *producer* stamps the timestamp (``ts``); the writer only stamps
    it when the caller does not supply one. Never derive time from the
    reader/consumer side.
  - Projections (reducers) are deterministic pure functions of the event
    stream — no wall-clock reads, no hidden state.
  - Correlation across events is done only via ids (``run_id``,
    ``parent_run_id``, ``agent``, ``elements``) — never by timestamp
    proximity, since clocks and delivery order are not guaranteed to
    line up across processes.
  - Events are lossless JSON: the ``payload`` must always round-trip
    through ``json.dumps``/``json.loads`` unchanged.
  - LLM events NEVER contain prompt/response text — this is a hard
    privacy boundary enforced by :func:`check_privacy`.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from src.tracing import implements_module
from src.utils.timeutil import _iso

implements_module(
    "COM-1946",
    "REQ-007",
    "CON-044",
    "ENT-008",
    "COM-689",
    "REQ-010",
    "COM-1193",
    "COM-095",
    "COM-074",
    "COM-674",
    "MOD-017",
    "ENT-013",
    "COM-146",
    "COM-246",
    "REQ-422",
    "COM-071",
    "COM-1646",
    "COM-072",
    "COM-088",
    "COM-389",
    "COM-295",
    "COM-296",
    "COM-240",
    "COM-241",
    "COM-328",
    "COM-304",
    "COM-242",
    "COM-281",
    "COM-334",
    "COM-333",
    "COM-335",
    "COM-261",
    "COM-262",
    "COM-282",
    "COM-283",
    "COM-286",
    "COM-588",
    "COM-164",
    "COM-165",
    "COM-126",
    "COM-214",
    "COM-215",
    "COM-531",
    "COM-182",
    "COM-974",
    "COM-181",
    "COM-084",
    "REQ-042",
    "REQ-043",
    "COM-300",
    "COM-305",
    "COM-301",
    "COM-366",
    "COM-307",
    "COM-308",
    "COM-310",
    "COM-933",
    "COM-939",
    "COM-940",
    "COM-2298",
    "COM-1554",
    "COM-941",
    "COM-343",
    "COM-835",
    "COM-1669",
    "COM-166",
    "COM-687",
    "COM-1579",
    "COM-986",
    "COM-714",
    "COM-197",
    "COM-198",
    "COM-199",
    "COM-200",
    "COM-320",
    "COM-323",
    "COM-324",
    "COM-325",
    "COM-607",
    "COM-1895",
    "COM-1672",
    "COM-1584",
    "COM-1449",
    "COM-419",
    "COM-329",
    "COM-331",
    "COM-332",
    "COM-089",
    "COM-122",
    "COM-671",
    "COM-653",
    "COM-162",
    "COM-1047",
    "COM-1820",
    "COM-128",
    "COM-1361",
    "COM-255",
    "COM-257",
    "COM-097",
    "COM-099",
    "REQ-019",
    "COM-085",
    "COM-083",
    "COM-117",
    "MOD-020",
    "MOD-015",
    "COM-109",
    "ENT-007",
    "COM-107",
    "COM-111",
    "COM-112",
    "COM-235",
    "COM-978",
    "COM-1596",
    "COM-3006",
    "COM-3033",
    "COM-3076",
    "COM-3078",
    note="COM-2198 COM-2199; ).; @implements COM-2206: SOUL version belongs in config/version.; ). This is what fills the ``verify`` group of; ). Exactly one pair per pause.; ). Exactly one pair per trip.; ) — and every other; ):; ): per prefix, dirs removed and bytes freed.; ). ``routing/updated`` is also",
)


# ── Kind pattern & known kinds ──

_KIND_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*$")

KNOWN_KINDS: frozenset[str] = frozenset(
    {
        "config/deprecated-name",
        "config/role-key-unknown",
        "run/start",
        "duty/proposal",
        "duty/decision",
        "duty/outcome",
        "duty/unappliable",
        "duty/missed-case",
        "operator/intervention",
        "question/asked",
        "question/answered",
        "question/closed",
        "duty/proposal-decided",
        "duty/proposal-executed",
        "duty/heartbeat",
        "duty/finding",
        "duty/fault-resolved",
        "duty/limit-reset",
        "duty/action-proposed",
        "duty/action",
        "duty/action-skipped",
        "duty/action-failed",
        "duty/action-reviewed",
        "duty/escalated",
        "duty/kpi",
        "duty/report",
        "run/end",
        # Persisted process profile metadata and artifact reference (COM-1454).
        "profile/recorded",
        "profile/migrated",
        "incident/cpu-degraded",
        "run/transcript",
        # A run-log line could not be written (filesystem error); the LLM
        # call went on — see src.llm.llm_run_recorder (
        "run/transcript-write-failed",
        "agent/start",
        "agent/end",
        "agent/paused",
        "agent/resumed",
        "llm/call-finished",
        # One Discuss turn on an element: thread, agent, question, reply,
        # rung, model and cost; read back by ``chat_thread``
        # (
        "discuss/turn",
        "discuss/thread",
        "discuss/feedback",
        "llm/prompt-over-budget",
        "llm/profile-decision",
        # A role with no ``roles.<role>.llm`` profile of its own was resolved
        # inside the project-wide default provider: the role, the provider,
        # the model and the marker that the project-wide setting (not a human
        # writing the role down) chose it — see src.providers.role_llm
        # (
        "llm/role-fallback",
        "tool/call",
        "tool/result",
        "element/changed",
        # One deterministic acceptance-criterion command rewritten from an old
        # test path to the one it moved to; see
        # scripts/retarget_moved_test_paths.py (
        "model/criterion-test-path-rewritten",
        "status/transition",
        "memory/write",
        "memory/read",
        # Self-improvement mechanism events (COM-2206..COM-2208).
        "config/version",
        "outcome/labeled",
        "kpi/value",
        "kpi/sample",
        "experiment/eligible",
        "experiment/assigned",
        "mechanism/finding",
        "prompt/assembled",
        "methodology/changed",
        "duplication/metrics",
        # A kernel-mandatory item was added to a project methodology that
        # lacked it: methodology, aspect, item (
        "methodology/kernel-item-added",
        # Failure-attribution outcome for one failed task attempt — see
        # attribution.events (
        "task/attributed",
        # One finished task's branch landed in the main working tree: the task
        # branch, the target branch and the target working tree it landed in,
        # the SHA of the resulting commit and whether it was a fast-forward —
        # written by the deterministic integration step of ``task_done``, see
        # delivery.task_integration (
        "task/merge",
        # The integration step found structural changes (deleted/moved files)
        # in the live tree after the task's start snapshot and decided to
        # rebase the task or restart it (
        "task/stale_snapshot",
        # One attempt of a delivery task failed, was evaluated by the tester,
        # and was decided on by a gate. Together with ``run/*`` these are the
        # events the ``task_records`` projection folds into one task record
        # per (task_id, attempt) — see src.journal.projections.task_records
        # (
        "task/failed",
        "evaluation/run",
        # ``gate/decision`` carries one gate decision, whose payload schema is
        # ENT-013's ``GateDecision`` — every field of it, written once per
        # decision (a self-review refusal and an escalation included) through
        # src.methodology.gate_decision.GateDecisionJournal
        # (
        "gate/decision",
        # One round of analysis-coordinator mediation on a review gate whose two
        # analysts disagreed: the positions, what the disagreement was about
        # and what the mediator did with it — at most two per gate, written
        # by src.methodology.gate_review.ReviewGate (
        "gate/review-round",
        # The tester's verdict on one attempt — the task, the attempt, the
        # verdict and the acceptance criteria it failed on — written once per
        # (task_id, attempt), see delivery.attempt_verify
        # (
        # the attempt's task record. A coder task's event also carries the
        # seconds it spent in vitest as ``vitest_seconds`` (
        "task/verify",
        # One gate run of vitest on a coder task: ``task_id``, ``vitest_seconds``;
        # summed into the attempt's ``task/verify`` (
        "gate/vitest",
        # A delivery plan held back instead of started, because another
        # source's active plan conflicts with it — see delivery.plan_start
        # (
        "delivery/plan-waiting",
        "delivery/stale-runs",
        "delivery/incident",
        # The tracestorage receiver is down and writes went to direct-fifo
        # (
        "tracestorage/receiver-unavailable",
        "tracestorage/not-migrated",
        "pause/lifted-despite-receiver",
        # A delivery plan closed — done, failed or cancelled — which is what
        # makes the plans waiting on it reconsidered; see
        # delivery.plan_close (
        "delivery/plan-closed",
        # The next wave held back because a task of the current one failed
        # and was not closed, naming the blocking task — see
        # delivery.task_events (
        "delivery/wave-blocked",
        # A role paused because its provider refused on a limit, and the
        # moment that pause lifted — see delivery.provider_pause
        # (
        # A commit to the public repository was refused by the commit gate —
        # either a pipeline role other than the owner attempted it, or the
        # public-tree audit found a violation — with the reason and the
        # audit/role detail; see scripts/commit_gate.py (
        "commit/blocked",
        "provider/rate_limited",
        "provider/resumed",
        # A growing-interval probe still found the paused account limited
        # past the stated reset time, so the pause was extended to the next
        # probe — see delivery.provider_pause (
        "provider/pause_extended",
        # A burst of limit refusals for one role crossed the configurable
        # threshold and dispatch to it halted, and the moment confirmed
        # availability lifted that halt — see delivery.surge_breaker
        # (
        "provider/surge_trip",
        "provider/surge_reset",
        # A remedy's subtasks created pending because their element is
        # blocked, and the one deterministic step that queues them when it
        # leaves blocked — see delivery.non_implementation
        # (
        "delivery/remedy-subtasks-held",
        "delivery/remedy-subtasks-queued",
        # A run that did not execute its task at all — the executor refused at
        # its "element is blocked" guard, or refused the run outright — kept
        # apart from a failure of execution by its own kind; see
        # delivery.non_implementation (
        "delivery/task-not-implemented",
        # A dispatch the preflight refused before any model was called: the
        # check codes and the element/dependency ids they failed over, the task
        # back in ``pending``, zero model calls and an attempt counter that did
        # not move. Its own kind, so that "the task was never runnable" is told
        # apart from a substantive failure of execution; see
        # delivery.preflight_dispatch (
        "delivery/task-preflight-refused",
        # A preflight refusal caused by the pool alone: every record the role
        # may launch on failed to launch, and the task is blocked for the
        # owner instead of held for a retry that cannot change the outcome —
        # role, ladder stage and the tried records with their reasons; see
        # delivery.preflight_dispatch (
        "delivery/task-launch-escalated",
        # A plan parked after two failures for the same non-execution reason,
        # with the reason and the count, and the moment it was let go again —
        # see delivery.non_implementation (
        "delivery/ack-missing",
        "delivery/ack-missing-closed",
        "delivery/plan-parked",
        "delivery/plan-resumed",
        # One remedy of the delivery manager's own closed set applied to a
        # failed task — with the class of the failure and the number of the
        # attempt beside it — and the one event written when that set is spent
        # and the escalation listing every tried remedy is built; see
        # delivery.failed_task_remedy (
        "delivery/failed-task-remedy-applied",
        "delivery/failed-task-remedy-exhausted",
        # The memory of error signatures: a failure repaired by the action its
        # signature already carries — with the signature, its three
        # components, the record it came from, the action and the new outcome,
        # and no model or human in it (
        # write into that memory: the analysis of a signature with no known
        # action, a human's answer recorded against the signature they were
        # shown, and the moment a stored action stops counting as a successful
        # one because the failure came back; see
        # delivery.failed_task_remedy and src.journal.error_signatures
        # (
        "delivery/error-signature-action-applied",
        "delivery/error-signature-recorded",
        # A run that ended without edits because it waited for a mechanism a
        # non-interactive run cannot observe: the task requeued with no
        # attempt spent and its element left unblocked, the mechanism named
        # and the repair chosen in place of a split — see
        # delivery.manager (
        "delivery/environment-stall-requeued",
        # An owner's gate decision over a change to the coder's toolset: who
        # approved it, when, and what it added or dropped — see
        # src.providers.coder_tool_policy (
        "coder/toolset_gate",
        # A task left in status ``failed`` with no next action assigned inside
        # the engine cycle the failure was recorded in — the plan id, the task
        # id and the class of the failure. The event is the defect itself: a
        # cycle in which every failed task got a remedy, a park or an
        # escalation writes nothing; see
        # delivery.failed_task_next_action (
        "delivery/failed-task-next-action-missing",
        # A stall the delivery manager found by itself: the queues empty and
        # the executors stopped on idle while plans still held unfinished
        # tasks. The first event carries how many executors are idle and how
        # many plans owe work, the second the action taken for one of those
        # plans, and the third the defect of a stall that outlived the engine
        # cycle it was first seen in; see delivery.idle_pipeline
        # (
        "delivery/idle-pipeline-detected",
        "delivery/idle-pipeline-plan-action",
        "delivery/idle-pipeline-unresolved",
        # The delivery manager's own pass over the elements standing in
        # ``blocked``. The first event carries how many of them there are and
        # how many had neither an active remedy nor an open question, the
        # second the action assigned to one such element — its id, how long it
        # has been blocked and the action chosen — and the third the defect of
        # an element left in that state longer than one engine cycle; see
        # delivery.blocked_element_sweep (
        "delivery/blocked-element-swept",
        "delivery/blocked-element-action",
        "delivery/blocked-element-unresolved",
        # The projection said ``blocked`` for an element whose model status is
        # something else: id, projected value and model status; the projection
        # is corrected from it (
        "delivery/state-drift",
        # An analysis-branch task (analysis-coordinator, analyst, judge) that
        # failed on infrastructure and was rescheduled for the same
        # assignee — cause, retry number and the next run's moment — and
        # the exhaustion of those retries, which blocks the task and raises
        # an internal escalation instead of a human question; see
        # delivery.analysis_retry (
        "delivery/analysis-retry-scheduled",
        "delivery/analysis-retries-exhausted",
        # A plan's deploy-test task failed: a retry within attempts.deploy
        # rescheduled the same task after the configured delay, or the
        # attempts ran out and the plan was blocked with a question put to
        # the owner naming the last recorded exit code and stdout tail — see
        # the delivery extension (
        "delivery/deploy-retry-scheduled",
        "delivery/deploy-retries-exhausted",
        # The deploy failed on the code breaking the build, deterministically
        # on one working-tree state: the one coder fix task that break gets,
        # carrying the extracted error line and the link to the whole deploy
        # output; one more plan joining the plans waiting on that task; and
        # the plan that waits on it instead of asking the owner anything —
        # see delivery.deploy_build_break and delivery.deploy_retry
        # (
        "delivery/deploy-fix-task-opened",
        "delivery/deploy-fix-plan-waiting",
        "delivery/deploy-waiting-on-fix",
        # Deploy failures sharing one normalised cause, merged into one
        # incident: the failure that opened it, every repeat that advanced its
        # counter and moved its link to the newest output, the one escalation
        # it gets, the pause of further deploy runs after N consecutive
        # failures of that cause, and the human's decision applied to every
        # merged failure at once — see delivery.deploy_incident
        # (
        "delivery/deploy-incident-opened",
        "delivery/deploy-incident-repeat",
        "delivery/deploy-incident-escalated",
        "delivery/deploy-incident-paused",
        "delivery/deploy-incident-resolved",
        # A spec-editor server process beyond the first on one project path,
        # journaled once per pid (
        "environment/extra-server-process",
        # One more validator→human round recorded against a source, so the
        # manager's own count of how many times this happened to it (not to
        # the run) is what a later question is planned against — see
        # delivery.validator_human_rounds (
        "delivery/validator-human-round-recorded",
        # A source edit closed its open cross-validation question as
        # superseded, naming the judged and the current source revision —
        # see the delivery engine's rule E1 (
        "delivery/analysis-question-superseded",
        # An answer to a cross-validation question matched none of the
        # declared options: it was kept as received next to the parse error,
        # the question stayed open and nothing was delegated — see
        # delivery.validation_question_answer (
        "delivery/validation-answer-unparsed",
        # One execution of the deterministic option -> action handler for a
        # cross-validation question: which variant was recognised (accept /
        # retry / not_a_bug) and which fixed action it triggered — see
        # delivery.validation_question_answer.record_handled_answer
        # (
        "delivery/validation-answer-handled",
        # A budget guarantee tripped, written into the task's history with its
        # cause, what had been spent and the rungs behind it: a dollar ceiling
        # reached (the task's or the wave's, running or refused before the
        # start), a rung whose attempts the policy has spent, and the climb
        # that ended unconfirmed and went to the owner — see
        # delivery.budget_history and delivery.budget_escalation
        # (
        "delivery/budget-cap-reached",
        "delivery/budget-attempts-exhausted",
        "delivery/budget-escalated",
        # The effective slot count of one delivery role, read from
        # delivery.workers.<role>.count at orchestrator startup, and — when
        # the account pool leaves an analysis role fewer usable records than
        # that — the lower count the pool capped it to, with the reason; see
        # delivery.wave_execution (
        "delivery/workers-slots-started",
        "delivery/workers-slots-capped",
        # One coder parallelism slot was granted against an isolated tree
        # that really exists — with that tree's path and the task branch — or
        # refused, with the machine-readable reason and the effective slot
        # count the refusal leaves behind; see delivery.coder_isolation
        # (
        "delivery/coder-slot-granted",
        "delivery/coder-slot-refused",
        # One deploy build and the content-hash revision id of the shared
        # working tree snapshot it was built from; see
        # the delivery extension (
        "delivery/deploy-snapshot-built",
        # The blue (control) and green (development) copies: which revision
        # the blue copy runs (published at every server start), a coder
        # slot's or a deploy task's refused write into it, one promotion of a
        # green revision into it, one rollback to the previous stored
        # revision, a promotion still waiting for its gate decision, which
        # revision the green stand serves and on which ports, and a restart
        # of the blue copy a green deploy asked for and did not get; see
        # the delivery extension (
        "delivery/blue-revision-running",
        "delivery/blue-copy-write-refused",
        "delivery/blue-revision-promoted",
        "delivery/blue-revision-rolled-back",
        "delivery/blue-promotion-awaiting-gate",
        "delivery/green-stand-deployed",
        "delivery/blue-restart-suppressed",
        # A post-promotion restart of the server or the execution loop: old
        # and new pid, previous and new revision (
        "delivery/blue-restart",
        # The execution loop's own exit (pid, reason, signal/exception) and
        # its liveness beat (pid, revision) (
        "loop/stopped",
        "loop/heartbeat",
        # A dead loop restarted by the control server: old/new pid and the
        # exit cause (
        "loop/restarted",
        # A loop start that failed: the reason (
        "loop/start-failed",
        # The control server declared the execution loop down after 2 missed
        # heartbeats, and aborted each unfinished run that loop owned
        # (
        "loop/down",
        "run/aborted",
        # A task ended by a loop or server restart, queued again (COM-2830).
        "delivery/restart-interruption",
        # The control loop restarting on the only basis it may — its own
        # release, carried out as a switch of the active copy: the revision
        # it moves from, the revision it moves to and the basis itself; see
        # the delivery extension (
        "delivery/control-loop-restarted",
        # A process of the project (control server, execution loop, worker)
        # started, naming the build revision it runs from; see the delivery
        # extension (
        "delivery/build-process-started",
        # One pinned build revision removed by retention: revision, freed_bytes
        # (
        "build/revision-pruned",
        # One build prune run as a disk-guard reclaimer: removed revisions with
        # freed_bytes, kept revisions with the reason (COM-2763)
        "build/revision-prune-report",
        # One deterministic rule of the methodology engine fired: the rule
        # id, the action and the elements it moved (
        "engine/rule",
        # One automatic repeat of the last transition of a plan stalled
        # between steps: plan id, transition kind, reason, age — see
        # delivery.stalled_resume (
        "engine/stalled-plan-resumed",
        # The owner picked a remedy for a plan that did not move after two
        # automatic retries: plan id, stall class, option (
        "plan/stall-remedy",
        # One allowed change of a plan's state, taken by the transition gate:
        # plan id, from/to states, the requesting rule and the triggering
        # event — see delivery.plan_transition (
        "plan/transition-recorded",
        # One transition the gate refused: everything the record carries plus
        # the refusal reason; the plan stays in its current state — see
        # delivery.plan_transition (
        "plan/transition-refused",
        # A stall/health rule met a superseded, cancelled or delivered plan and
        # left it alone: plan id, reason, rule — once per plan and rule, see
        # delivery.skip_dead_plan (
        "engine/rule-skipped",
        # One per engine start that skipped transition events older than
        # delivery.catch_up_hours: rule, count, seq range (
        "engine/catch-up-skipped",
        # One disparity the periodic state-reconciliation pass found and
        # acted on: the element id, the plan id and the disparity class
        # (done_without_verify, failed_without_remedy,
        # superseded_not_migrated, stale_no_events) — see
        # the reconciliation pass (
        "engine/reconciliation",
        # One forced reconciliation pass — triggered by a server restart or
        # a hotfix, run to completion before any new task leaves the queue
        # — naming the trigger and, for every disparity class, how many were
        # found and how many were fixed; written even when both are zero, so
        # a forced run is never silently skipped; see
        # the reconciliation pass (
        "engine/reconciliation-forced",
        # The duty engineer's own records, all of them stamped with the agent
        # key ``ops`` so they select apart from every other role's: one run of
        # the seven deterministic health checks (the tick, the checks performed
        # and the result of each), one applied standard action of the closed
        # list (check, anomaly signature, action, addressee, outcome), the
        # owner's escalation raised in place of an action, a tick whose checks
        # did not run and why, and the morning summary handed to the owner —
        # see ops.journal (
        "ops/checks-run",
        "ops/action-applied",
        "ops/escalated",
        "ops/tick-skipped",
        "ops/morning-summary",
        # The Ops tick's sweep of stale ``spec-editor-verify-*`` tree copies:
        # ``verify-trees-cleaned`` (count, bytes) only when count > 0, and
        # ``verify-tree-cleanup-failed`` (path, error) once per path — see
        # the verify tree sweep (
        "ops/verify-trees-cleaned",
        "ops/verify-tree-cleanup-failed",
        # Stale test roots and temporary packages/ copies removed on the Ops
        # tick: count and bytes, only when count > 0 (
        "ops/test-roots-cleaned",
        # The Ops tick's whole-suite health run (
        # passed, failed and failed_files of one pytest run on the promoted build.
        "ops/test-suite",
        # Ops tick: revisions folder size and snapshot count (
        "ops/revisions-size",
        # Ops tick: the archive move last ran over twice its period ago, every tick
        "ops/archive-overdue",
        # The temp-dir sweep (
        "housekeeping/temp-swept",
        # A source's cost/failure account (COM-418) crossing its configured
        # threshold: the breach itself, the source's records being held from
        # issue, the one review it opens for the delivery manager in Ops, and
        # the explicit decision made on that review — see
        # the delivery plugin (source_threshold) (
        "source/threshold-breached",
        "source/hold",
        "source/review-created",
        "source/resume-decided",
        # The deterministic health linter of every current plan: one record per
        # firing (plan, task when there is one, defect class, level), the work
        # signal opened for a (plan, defect class) pair and handed to the
        # delivery manager and to Ops, its close once the defect is no longer
        # found, and one repaired defect of the explicit one-shot repair (plan,
        # task, defect class, action taken) — see delivery.plan_health,
        # delivery.plan_health_signals and delivery.plan_health_repair
        # (
        "delivery/plan-health-defect",
        "delivery/plan-health-signal-opened",
        "delivery/plan-health-signal-closed",
        "delivery/plan-health-repaired",
        # A task re-issued on an allowed alternative model instead of waiting
        # out the limit — from_provider/from_model, to_provider/to_model and
        # the reason; see provider_pipeline.model_registry (
        "provider/rerouted",
        # A task re-dispatched from a limited pool record onto another
        # record of the pool, before the run on the new record starts —
        # from/to account_id, model, reason, disabled_until of the left
        # record and task_id; see provider_pipeline.account_rotation
        # (
        "provider/account_rotated",
        # A task whose readiness guard refused because an acceptance command
        # selected 0 tests, sent once more to the same coder with the command
        # and the pytest output in the brief — task_id, coder, command, reason;
        # see src.providers.coder_task (
        "task/redispatched",
        # A pool record whose CLI refused it at account level (on hold,
        # revoked token, 401) was marked unusable — once per account; see
        # the account pool of provider_pipeline (
        "pool/account-unusable",
        # What MCP access an agent-role launch resolved to — role,
        # reachable or not, endpoint, allowlist size. Exactly one per
        # role provider; see src.providers.mcp_access
        # (
        "mcp/access_resolved",
        # One per MCP tools/call — tool, role, run, task, duration, result
        # size, ok/error, read|write; see src.mcp.server._record_tool_call
        # (
        "mcp/tool_called",
        # A run stopped after 8 identical consecutive tool calls — tool,
        # count, reason "loop", task_failure false; see
        # src.llm.repeat_call_guard (
        "run/loop_stopped",
        # The server process came up: why it came back (a requested restart's
        # reason, or "cold_start"), the bundle it is running and what the
        # previous process exited with. Written exactly once per process,
        # before it accepts any new task — see src/mcp/restart.py
        # (
        "server/restarted",
        # A call carrying another project's key (or none) was refused by the
        # single-project engine with 403 project_mismatch
        # (
        "server/project_mismatch",
        # The drain that precedes a restart: the request (its reason and the
        # runs busy at that moment), the outcome (which runs finished
        # normally, which were cut short and re-queued), and a restart that
        # was skipped because no loaded server module changed — see
        # data/restart_drain.py (
        "server/restart_requested",
        "server/drain_done",
        "server/restart_skipped",
        # A restart request the control loop refused because its basis was an
        # execution-loop event (a coder edit, a stand build/deploy/restart, a
        # failed execution-loop role) rather than the control loop's own
        # release — see src/mcp/restart.py (
        "server/restart_refused",
        # The routing-policy calibrator: a policy version accepted or rolled
        # back, a candidate rejected on its doubly-robust evaluation, a class
        # no allowed ladder could serve at its threshold, and an attempt a
        # safety invariant refused — see data/routing_calibrator.py,
        # data/routing_policy_eval.py and data/routing_first_step.py
        # (
        # what a published version of delivery/routing.yaml is announced under,
        # with the reason it changed and the previous version to roll back to —
        # see the plugin's model_router/publication.py (
        "routing/updated",
        "routing/rejected",
        "routing/degraded",
        "routing/blocked",
        # One task's routing decision: the context, the ladder, the budget
        # and whether the policy or the starting heuristic decided it — see
        # the plugin's model_router/policy.py (
        "routing/decided",
        # The priors set in force changed: the version now current, the one it
        # replaced, and — when a pulled set was refused as invalid or
        # incompatible — the rollback that put the previous one back. See
        # the plugin's stats_priors/client.py (
        "routing/priors_updated",
        # One move of a manager's delegate cycle — the step left, the step
        # entered, the subtask, the role and why the machine moved. One per
        # transition, since every transition of the cycle is journalled; see
        # src/delegation/cycle.py (
        "delegation/transition",
        # The verifier of a task was assigned, or was refused because it is
        # not independent enough of the performer — the two roles, the code of
        # the refusal, the axes it was refused on, the distance and the
        # threshold, flat so the web UI reads them straight off the line; see
        # src/delegation/validator_assignment.py (
        "delegation/validator-assigned",
        "delegation/validator-blocked",
        # An agent-originated write to a composed role's SOUL field was
        # refused — the role, whether it would have created or changed the
        # description, and who tried. The field is human-authored, so the
        # attempt is audited rather than only dropped; see
        # src/delegation/role_store.py (
        "delegation/soul-write-rejected",
        # One choice of skills for a run — the task, the required skill
        # vector, the chosen and added skills and the score; see
        # src/delegation/skill_choice_journal.py (
        "delegation/skill-choice",
        # The four moments of a skill's lifecycle, each carrying task_id,
        # role_id, skill_id, attempt_no and budget_left: the trial run of a
        # newly picked skill permitted, its outcome (success|failure), the
        # pin a confirmed trial leaves on the role, and the ladder step a
        # failed one advances to — see the delivery plugin's skill telemetry, folded
        # for the dashboard by the delivery plugin (skill_lifecycle projection)
        # (
        "skill/trial-started",
        "skill/trial-result",
        "skill/pinned-to-role",
        "ladder/step-advanced",
        # A candidate skill's replay verification decided — promoted,
        # discarded, or left trial for lack of a matching failure to replay —
        # see the plugin's attribution/skill_replay.py (
        "skill/replay-verified",
        # A repeating human/operator decision or manual check reached its
        # threshold and was filed as an automation source (ordinary
        # analysis -> plan -> code -> tester source), or repeated again
        # against a source already filed — see
        # delivery.repeated_decision_detector (
        "delivery/automation-source-filed",
        "delivery/automation-source-repeat-recorded",
        # Which plugins (and which profile) produced the events that follow —
        # written once per process per project by src/journal/fingerprint.py.
        # Core's, not a plugin's: the whole value of the event is that it is
        # present even when no plugin is.
        "plugins/loaded",
        # An expected plugin failed to load at start: {plugin, error} (COM-1694).
        "plugins/load-failed",
        # The event store brought runtime/events.db up to the current record
        # schema on open: payload {from, to} (
        "journal/schema-migrated",
        "journal/store_consolidated",  # COM-2136: explicit, measured migration.
        # element/changed records the element_versions fold counted as
        # metadata, once per writer: payload {writer, count} (
        "journal/foreign-write",
        # Anonymized unhandled error signature (exception_type, module, line, version).
        "error/signature",
        # First-run funnel lifecycle steps (COM-3076).
        "funnel/init-completed",
        "funnel/mcp-connected",
        "funnel/pool-accepted",
        "funnel/pool-refused",
        "funnel/ui-view-opened",
    }
)
# Event kinds owned by a plugin (see docs/PLUGINS.md) are registered
# back in via ``SpecEditorPlugin.register_event_kinds()`` (see
# ``get_merged_known_kinds()`` below) when that plugin is installed;
# without it, the journal writer still *accepts* them (kind validation is
# just the ``<namespace>/<name>`` pattern — see ``_validate_kind_pattern``
# below), only ``is_known_kind()`` stops reporting them as known.


def get_merged_known_kinds() -> frozenset[str]:
    """:data:`KNOWN_KINDS` plus every plugin-registered event kind
    (``SpecEditorPlugin.register_event_kinds``).

    A plugin whose ``register_event_kinds()`` raises is skipped (logged)
    so one broken plugin can't break "known kind" checks for anyone else.
    """
    from src.hooks import get_plugins

    extra: set[str] = set()
    for plugin in get_plugins():
        try:
            kinds = plugin.register_event_kinds()
        except Exception:
            import logging

            logging.getLogger(__name__).warning(
                "Plugin %s.register_event_kinds() raised; skipping.",
                type(plugin).__name__,
                exc_info=True,
            )
            continue
        extra |= set(kinds or ())
    if not extra:
        return KNOWN_KINDS
    return KNOWN_KINDS | extra


def is_known_kind(kind: str) -> bool:
    """True if ``kind`` is one of the documented :data:`KNOWN_KINDS` or a
    kind a plugin registered via ``register_event_kinds()``.

    Unknown kinds that still match the ``<namespace>/<name>`` pattern are
    accepted by the writer/model for extensibility — this helper is for
    callers (e.g. UIs) that want to distinguish "known" from "custom".
    """
    return kind in get_merged_known_kinds()


# ── Privacy guard ──

LLM_FORBIDDEN_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "prompt",
        "prompts",
        "messages",
        "content",
        "response",
        "system_prompt",
        "completion",
        "text",
        "reasoning",
    }
)


class JournalPrivacyError(ValueError):
    """Raised when an LLM-related event payload contains prompt/response text."""


def check_privacy(kind: str, payload: dict[str, Any]) -> None:
    """Raise :class:`JournalPrivacyError` if ``payload`` leaks prompt/response text.

    Applies to any ``kind`` starting with ``"llm/"`` and to
    ``"prompt/assembled"``. Only top-level keys are checked, matched
    case-insensitively against :data:`LLM_FORBIDDEN_PAYLOAD_KEYS`.
    """
    if not (kind.startswith("llm/") or kind == "prompt/assembled"):
        return
    present = {str(key).lower() for key in payload} & LLM_FORBIDDEN_PAYLOAD_KEYS
    if present:
        raise JournalPrivacyError(
            f"Event kind {kind!r} payload contains forbidden key(s) "
            f"{sorted(present)!r}; LLM events must never carry prompt/response text."
        )


# ── Timestamp helper ──


def now_ts() -> str:
    """Return the current UTC time as canonical ISO-8601 with millisecond precision.

    Example: ``2026-09-18T10:31:02.114Z``
    """
    return _iso()


# ── Event model ──


class JournalEvent(BaseModel):
    """A single append-only journal record.

    ``seq`` is assigned by the writer (global, monotonic across month
    files); ``ts`` is stamped by the producer. Consumers must correlate
    events only via ``run_id``/``parent_run_id``/``agent``/``elements``.
    """

    seq: int = Field(
        ge=1, description="Monotonic sequence number, assigned by the writer"
    )
    ts: str = Field(
        description="ISO-8601 UTC ts with ms, e.g. '2026-09-18T10:31:02.114Z'"
    )
    kind: str = Field(description="Event kind, '<namespace>/<name>', e.g. 'run/start'")
    run_id: str | None = Field(default=None, description="Run this event belongs to")
    parent_run_id: str | None = Field(default=None, description="Parent run id, if any")
    agent: str | None = Field(
        default=None, description="Agent key that produced this event"
    )
    elements: list[str] = Field(
        default_factory=list, description="Element ids this event touches"
    )
    env: str | None = Field(
        default=None, description="Environment label, e.g. 'staging'/'prod'"
    )
    payload: dict[str, Any] = Field(
        default_factory=dict, description="Event-specific, lossless JSON"
    )

    @property
    def project(self) -> str | None:
        """Project key the writer stamped into the record (FIE-029)."""
        value = self.payload.get("project")
        return str(value) if value else None

    @field_validator("kind")
    @classmethod
    def _validate_kind_pattern(cls, value: str) -> str:
        if not _KIND_PATTERN.match(value):
            raise ValueError(
                f"Invalid event kind {value!r}: must match '<namespace>/<name>' "
                f"(pattern {_KIND_PATTERN.pattern!r})"
            )
        return value

    @field_validator("payload")
    @classmethod
    def _validate_payload_is_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            json.dumps(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"payload must be JSON-serializable: {exc}") from exc
        return value
