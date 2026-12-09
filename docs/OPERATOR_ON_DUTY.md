The resident operator runs with the control HTTP server. Remedies start in dry-run mode and write `duty/action-proposed`. Enable a class explicitly in the project's `local.yaml`:

```yaml
duty:
  apply_classes:
    re-dispatch: true
    terminate-plan: false
    human-answer-retry: false
    restart-loop: false
    kill-orphans: false
    disk-reclaim: false
```

Each class can also qualify automatically after at least 20 distinct human reviews with at least 90% agreement. Reviews are scoped to the class and reference a real journal `action_id`; repeating a review cannot increase its sample count. `false` leaves the class subject to this qualification rule. An absent policy starts with no owner-enabled classes. Invalid policy values are reported as configuration errors and enable no classes.

Record an operator's decision after applying or declining a proposal manually, or after reviewing an automatic action:

```python
from src.agents.duty_service import review_duty_action

review_duty_action(project_path, action_id, agreed=True, actor="operator")
```

The supported classes and their bounds are:

| Class | Permitted effect |
| --- | --- |
| `re-dispatch` | Ask the delivery manager to dispatch ready, unqueued work in a live plan. |
| `terminate-plan` | Mark a duplicate or dead-end plan terminal, without changing element status or submitting intake. A plan with work in flight cannot be terminated. |
| `human-answer-retry` | Answer `retry` through the question/`human_answer` path for an environmental task that is out of attempts. The question must be technical, addressed to the team, open, and offer retry. |
| `restart-loop` | Remove a stale drain file and start the execution loop on the current pinned build through the supervisor script. A live loop is excluded. |
| `kill-orphans` | Stop project-owned fixture/test servers older than 30 minutes whose parent is dead. Live task servers and unowned processes are excluded. |
| `disk-reclaim` | Run stale verify-copy cleanup and build-revision pruning under their existing age, live-run and retention rules. |

Every effect rechecks fresh subject state. Applied actions write `duty/action` with class, subject, immutable before/after snapshots and an action id. Failures write `duty/action-failed`; they do not count as applied actions. The Inbox/Ops duty summary includes these records and links to their journal entries.

Product/owner questions, closing or deprecating elements, config edits, promotion/rollback, build deletion outside retention, git operations and actions costing more than $0.50 are escalated without running an effect. One owner question is stored for each matter; a resident pass does not repeat it. Non-finite cost estimates are also escalated.

Every 30 minutes, the role puts a report in Inbox with all queue counts, numbered priority/source/subtask/summary rows and findings/actions since the previous successful report. The report cursor and class reviews are journal-backed and survive restart. A sequence watermark retains events arriving during publication for the next report.

`duty/kpi` records mean fault-to-detection seconds for newly detected faults in the report interval, applied actions per UTC day, actions rejected by human review per UTC day of application, and human escalations per UTC day. Unknown fault onset is represented by a null detection-time KPI rather than zero.
