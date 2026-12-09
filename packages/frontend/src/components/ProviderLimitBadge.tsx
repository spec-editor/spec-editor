"use client";

/**
 * @implements WID-043
 *
 * The indicator a role paused on a provider limit is shown with, in the Agents
 * inspector (SCR-014) and in the compact engine strip. Purely presentational,
 * exactly like `AgentSessionBadge` (WID-049): it takes the already-derived
 * `ProviderLimitWait` as a prop, so both surfaces render the same wording,
 * icon and colour, and `compact` only drops the label — never changes it.
 *
 * The colour is the warning accent and the icon an hourglass, deliberately
 * neither of the two states this must not be confused with: `error` ("error")
 * and a blocked element both read red. Waiting out a limit cost the task
 * nothing (COM-088), and it has to look like it.
 *
 * Nothing here decides when the state ends: the caller — `useProviderLimitWaits`
 * — drops the role's entry on `provider/resumed`, this unmounts, and the role
 * goes back to whatever its ordinary badge says, with no reload.
 */
import { colors } from "@/styles/theme";
import {
  providerLimitWaitLabel,
  providerLimitWaitTooltip,
  type ProviderLimitWait,
} from "@/domain/provider-limit-wait";

export interface ProviderLimitBadgeProps {
  wait: ProviderLimitWait;
  /** Engine strip: icon only, with the full text kept in the tooltip. */
  compact?: boolean;
  className?: string;
}

export function ProviderLimitBadge({ wait, compact, className }: ProviderLimitBadgeProps) {
  const label = providerLimitWaitLabel(wait);
  const reasonTooltip = providerLimitWaitTooltip(wait);

  return (
    <span
      className={`provider-limit-badge${compact ? " provider-limit-badge-compact" : ""} ${className || ""}`}
      data-spec-id="WID-043"
      data-testid="provider-limit-badge"
      data-role={wait.role}
      data-reason={wait.reason}
      data-estimated={wait.estimated ? "true" : "false"}
      title={compact ? `${label} · ${reasonTooltip}` : reasonTooltip}
      style={{ color: colors.accent.warning }}
    >
      <span className="provider-limit-badge-icon" aria-hidden="true">
        ⏳
      </span>
      {!compact && <span className="provider-limit-badge-label">{label}</span>}
    </span>
  );
}
