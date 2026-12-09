"use client";

/**
 * @implements WID-047
 * @implements WID-045
 *
 * Shared renderer for `InboxAction[]` — the Approve/Reject/Answer/Retry/
 * Refine buttons a row offers. Used by both the Owner Inbox list row
 * (`OwnerInboxScreen`) and the details panel (`InboxDetailsPanel`) so the
 * two always render the exact same actions for the same item, instead of
 * each maintaining its own button markup that could drift out of sync.
 */
import type { InboxAction } from "./inboxDetails";

export interface InboxRowActionsProps {
  actions: InboxAction[];
  containerClassName: string;
  actionClassName: string;
  /** Row rendering needs this so a click on an action doesn't also select the row. */
  stopPropagation?: boolean;
}

export function InboxRowActions({
  actions,
  containerClassName,
  actionClassName,
  stopPropagation,
}: InboxRowActionsProps) {
  if (actions.length === 0) return null;

  return (
    <div className={containerClassName} data-spec-id="WID-045">
      {actions.map((action) => (
        <button
          key={action.id}
          type="button"
          className={action.secondary ? `${actionClassName} ${actionClassName}-secondary` : actionClassName}
          data-tip={action.tip}
          disabled={action.disabled}
          onClick={(e) => {
            if (stopPropagation) e.stopPropagation();
            action.onSelect();
          }}
        >
          {action.label}
        </button>
      ))}
    </div>
  );
}
