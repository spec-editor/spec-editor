"use client";

/**
 * «Support spec-editor» header control, limits panel, activity view and bonus
 * progress indicator in the free-version WID-027 header slot.
 *
 * @implements WID-163
 * @implements WID-163.render_support_control
 */
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { AccessibleModal } from "@/components/ui/AccessibleModal";
import { uiText } from "@/config/uiPresentation";

export const SUPPORT_STORAGE_KEY = "specEditor.supportContribution";

export interface SupportLimits {
  cpuSharePercent: number;
  diskSpaceGb: number;
  windowSharePercent: number;
  allowedHours: string;
  account: string;
}

export interface SupportActivity {
  runs: number;
  tokens: number;
  windowShareUsedPercent: number;
}

export interface SupportBonus {
  progressPercent: number;
  targetWindowSharePercent: number;
  freeMonthsEarned: number;
}

export interface SupportState {
  enabled: boolean;
  limits: SupportLimits;
  activity: SupportActivity;
  bonus: SupportBonus;
}

export interface PartialSupportState {
  enabled?: boolean;
  limits?: Partial<SupportLimits>;
  activity?: Partial<SupportActivity>;
  bonus?: Partial<SupportBonus> & { acceptedWindowSharePercent?: number };
}

export interface SupportSpecEditorProps {
  paid?: boolean;
}

export const DEFAULT_SUPPORT_STATE: SupportState = {
  enabled: false,
  limits: {
    cpuSharePercent: 25,
    diskSpaceGb: 10,
    windowSharePercent: 10,
    allowedHours: "22:00-07:00",
    account: "",
  },
  activity: {
    runs: 0,
    tokens: 0,
    windowShareUsedPercent: 0,
  },
  bonus: {
    progressPercent: 0,
    targetWindowSharePercent: 20,
    freeMonthsEarned: 0,
  },
};

interface SupportWindow {
  __SPEC_EDITOR_SUPPORT_STATE__?: PartialSupportState;
  __SPEC_EDITOR_SUPPORT_API__?: string;
  __SPEC_EDITOR_UPDATE_SESSION__?: string;
}

function clampPercent(value: number): number {
  return Math.min(100, Math.max(0, Math.round(value)));
}

function finiteOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

export function normalizeSupportState(
  raw?: PartialSupportState | null,
  base: SupportState = DEFAULT_SUPPORT_STATE,
): SupportState {
  if (!raw || typeof raw !== "object") return base;
  const limits = raw.limits ?? {};
  const activity = raw.activity ?? {};
  const bonus = raw.bonus ?? {};
  const target = Math.max(1, finiteOr(bonus.targetWindowSharePercent, base.bonus.targetWindowSharePercent));
  const rawProgress =
    typeof bonus.progressPercent === "number" && Number.isFinite(bonus.progressPercent)
      ? bonus.progressPercent
      : typeof bonus.acceptedWindowSharePercent === "number" && Number.isFinite(bonus.acceptedWindowSharePercent)
        ? (bonus.acceptedWindowSharePercent / target) * 100
        : base.bonus.progressPercent;

  return {
    enabled: typeof raw.enabled === "boolean" ? raw.enabled : base.enabled,
    limits: {
      cpuSharePercent: Math.min(100, Math.max(1, finiteOr(limits.cpuSharePercent, base.limits.cpuSharePercent))),
      diskSpaceGb: Math.max(1, finiteOr(limits.diskSpaceGb, base.limits.diskSpaceGb)),
      windowSharePercent: Math.min(
        100,
        Math.max(1, finiteOr(limits.windowSharePercent, base.limits.windowSharePercent)),
      ),
      allowedHours:
        typeof limits.allowedHours === "string" && limits.allowedHours.trim()
          ? limits.allowedHours.trim()
          : base.limits.allowedHours,
      account: typeof limits.account === "string" ? limits.account.trim() : base.limits.account,
    },
    activity: {
      runs: Math.max(0, Math.trunc(finiteOr(activity.runs, base.activity.runs))),
      tokens: Math.max(0, Math.trunc(finiteOr(activity.tokens, base.activity.tokens))),
      windowShareUsedPercent: Math.max(
        0,
        finiteOr(activity.windowShareUsedPercent, base.activity.windowShareUsedPercent),
      ),
    },
    bonus: {
      progressPercent: clampPercent(rawProgress),
      targetWindowSharePercent: target,
      freeMonthsEarned: Math.max(0, Math.trunc(finiteOr(bonus.freeMonthsEarned, base.bonus.freeMonthsEarned))),
    },
  };
}

export function readStoredSupportState(): SupportState {
  if (typeof window === "undefined") return DEFAULT_SUPPORT_STATE;
  const win = window as unknown as SupportWindow;
  let merged = normalizeSupportState(win.__SPEC_EDITOR_SUPPORT_STATE__, DEFAULT_SUPPORT_STATE);
  try {
    const stored = window.localStorage.getItem(SUPPORT_STORAGE_KEY);
    if (stored) {
      merged = normalizeSupportState(JSON.parse(stored) as PartialSupportState, merged);
    }
  } catch {
    // Storage may be restricted in private browsing or embedded webviews.
  }
  return merged;
}

function writeStoredSupportState(next: SupportState): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(SUPPORT_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Ignore storage write errors.
  }
}

export function formatTokens(tokens: number): string {
  return Math.max(0, Math.trunc(tokens))
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

// @implements WID-163
// @implements WID-163.render_support_control
export function SupportSpecEditor({ paid = false }: SupportSpecEditorProps = {}) {
  const formId = useId();
  const [state, setState] = useState<SupportState>(readStoredSupportState);
  const [open, setOpen] = useState(false);
  const [draftEnabled, setDraftEnabled] = useState(state.enabled);
  const [draftCpu, setDraftCpu] = useState(String(state.limits.cpuSharePercent));
  const [draftDisk, setDraftDisk] = useState(String(state.limits.diskSpaceGb));
  const [draftWindow, setDraftWindow] = useState(String(state.limits.windowSharePercent));
  const [draftHours, setDraftHours] = useState(state.limits.allowedHours);
  const [draftAccount, setDraftAccount] = useState(state.limits.account);
  const [error, setError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState(false);

  const syncDraft = useCallback((source: SupportState) => {
    setDraftEnabled(source.enabled);
    setDraftCpu(String(source.limits.cpuSharePercent));
    setDraftDisk(String(source.limits.diskSpaceGb));
    setDraftWindow(String(source.limits.windowSharePercent));
    setDraftHours(source.limits.allowedHours);
    setDraftAccount(source.limits.account);
  }, []);

  useEffect(() => {
    const initial = readStoredSupportState();
    setState(initial);
    syncDraft(initial);
    const endpoint = (window as unknown as SupportWindow).__SPEC_EDITOR_SUPPORT_API__;
    if (!endpoint) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await fetch(endpoint, { cache: "no-store" });
        if (!response.ok || cancelled) return;
        const payload = (await response.json()) as PartialSupportState;
        if (cancelled) return;
        setState((prev) => {
          const next = normalizeSupportState(payload, prev);
          writeStoredSupportState(next);
          syncDraft(next);
          return next;
        });
      } catch {
        // Keep local configuration when no backend route answers.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [syncDraft]);

  const handleOpen = () => {
    syncDraft(state);
    setError(null);
    setSavedNotice(false);
    setOpen(true);
  };

  const handleClose = () => {
    setOpen(false);
    setError(null);
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    const cpu = Number(draftCpu.trim());
    if (!draftCpu.trim() || !Number.isFinite(cpu) || cpu < 1 || cpu > 100) {
      setError(uiText("supportValidationCpu"));
      setSavedNotice(false);
      return;
    }
    const disk = Number(draftDisk.trim());
    if (!draftDisk.trim() || !Number.isFinite(disk) || disk < 1) {
      setError(uiText("supportValidationDisk"));
      setSavedNotice(false);
      return;
    }
    const windowShare = Number(draftWindow.trim());
    if (!draftWindow.trim() || !Number.isFinite(windowShare) || windowShare < 1 || windowShare > 100) {
      setError(uiText("supportValidationWindow"));
      setSavedNotice(false);
      return;
    }
    const allowedHours = draftHours.trim();
    if (!allowedHours) {
      setError(uiText("supportValidationHours"));
      setSavedNotice(false);
      return;
    }
    const account = draftAccount.trim();
    const updated: SupportState = {
      ...state,
      enabled: draftEnabled,
      limits: {
        cpuSharePercent: cpu,
        diskSpaceGb: disk,
        windowSharePercent: windowShare,
        allowedHours,
        account,
      },
    };

    setError(null);
    setState(updated);
    writeStoredSupportState(updated);
    syncDraft(updated);
    setSavedNotice(true);

    const win = window as unknown as SupportWindow;
    const endpoint = win.__SPEC_EDITOR_SUPPORT_API__;
    if (endpoint) {
      try {
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        if (win.__SPEC_EDITOR_UPDATE_SESSION__) {
          headers["X-Spec-Editor-Session"] = win.__SPEC_EDITOR_UPDATE_SESSION__;
        }
        const response = await fetch(endpoint, {
          method: "POST",
          headers,
          body: JSON.stringify({ enabled: updated.enabled, limits: updated.limits }),
        });
        if (response.ok) {
          const payload = (await response.json()) as PartialSupportState;
          const confirmed = normalizeSupportState(payload, updated);
          setState(confirmed);
          writeStoredSupportState(confirmed);
          syncDraft(confirmed);
        }
      } catch {
        // Local persistence already captured the owner's saved limits.
      }
    }
  };

  const modeText = uiText(state.enabled ? "supportStateOn" : "supportStateOff");
  const bonusPercent = state.bonus.progressPercent;

  return (
    <div
      className="support-spec-editor"
      data-spec-id="WID-163"
      data-testid="support-spec-editor"
      data-state={state.enabled ? "on" : "off"}
    >
      <button
        type="button"
        className={`toolbar-btn support-control-btn${state.enabled ? " active" : ""}`}
        data-testid="support-spec-editor-button"
        data-state={state.enabled ? "on" : "off"}
        disabled={open}
        data-tip={uiText(state.enabled ? "supportButtonTipOn" : "supportButtonTipOff")}
        onClick={handleOpen}
      >
        <span className="support-control-dot" aria-hidden="true" />
        <span>{uiText("supportSpecEditor")}</span>
        <span className="support-control-state" data-testid="support-control-state">
          {modeText}
        </span>
      </button>

      {!paid && (
        <div
          className="support-bonus-progress"
          role="progressbar"
          aria-label={uiText("supportBonusProgressLabel")}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={bonusPercent}
          data-testid="support-bonus-progress"
          data-tip={uiText("supportBonusProgressTip", {
            percent: bonusPercent,
            target: state.bonus.targetWindowSharePercent,
          })}
        >
          <span className="support-bonus-track" aria-hidden="true">
            <span className="support-bonus-fill" style={{ width: `${bonusPercent}%` }} />
          </span>
          <span className="support-bonus-text" data-testid="support-bonus-percent">
            {uiText("supportBonusShort", { percent: bonusPercent })}
          </span>
        </div>
      )}

      {open && (
        <AccessibleModal labelledBy={`${formId}-heading`} onDismiss={handleClose}>
          <div className="edit-modal-header">
            <span id={`${formId}-heading`} className="edit-modal-title">
              {uiText("supportDialogTitle")}
            </span>
            <button
              type="button"
              className="edit-modal-close"
              aria-label={uiText("supportClose")}
              onClick={handleClose}
            >
              ×
            </button>
          </div>
          <div className="edit-modal-body">
            <form className="edit-form" noValidate onSubmit={handleSubmit} data-testid="support-form">
              <div className="edit-form-fields">
                <p className="support-dialog-intro">{uiText("supportDialogIntro")}</p>

                <div className="support-toggle-card">
                  <div className="support-toggle-copy">
                    <label className="support-toggle-label" htmlFor={`${formId}-enabled`}>
                      <input
                        id={`${formId}-enabled`}
                        type="checkbox"
                        checked={draftEnabled}
                        onChange={(e) => {
                          setDraftEnabled(e.target.checked);
                          setSavedNotice(false);
                        }}
                        data-testid="support-mode-toggle"
                      />
                      <span>{uiText("supportModeLabel")}</span>
                    </label>
                    <span className="support-toggle-hint">
                      {uiText(draftEnabled ? "supportModeEnabledHint" : "supportModeDisabledHint")}
                    </span>
                  </div>
                  <span className="support-control-state" data-testid="support-draft-state">
                    {uiText(draftEnabled ? "supportStateOn" : "supportStateOff")}
                  </span>
                </div>

                <div className="support-section">
                  <span className="support-section-title">{uiText("supportLimitsHeading")}</span>
                  <div className="support-limits-grid">
                    <div className="edit-form-row">
                      <label className="edit-form-label" htmlFor={`${formId}-cpu`}>
                        {uiText("supportCpuLabel")}
                      </label>
                      <input
                        id={`${formId}-cpu`}
                        type="number"
                        min={1}
                        max={100}
                        className="edit-form-input"
                        value={draftCpu}
                        onChange={(e) => {
                          setDraftCpu(e.target.value);
                          setSavedNotice(false);
                        }}
                        data-testid="support-limit-cpu"
                      />
                    </div>

                    <div className="edit-form-row">
                      <label className="edit-form-label" htmlFor={`${formId}-disk`}>
                        {uiText("supportDiskLabel")}
                      </label>
                      <input
                        id={`${formId}-disk`}
                        type="number"
                        min={1}
                        className="edit-form-input"
                        value={draftDisk}
                        onChange={(e) => {
                          setDraftDisk(e.target.value);
                          setSavedNotice(false);
                        }}
                        data-testid="support-limit-disk"
                      />
                    </div>

                    <div className="edit-form-row">
                      <label className="edit-form-label" htmlFor={`${formId}-window`}>
                        {uiText("supportWindowLabel")}
                      </label>
                      <input
                        id={`${formId}-window`}
                        type="number"
                        min={1}
                        max={100}
                        className="edit-form-input"
                        value={draftWindow}
                        onChange={(e) => {
                          setDraftWindow(e.target.value);
                          setSavedNotice(false);
                        }}
                        data-testid="support-limit-window"
                      />
                    </div>

                    <div className="edit-form-row">
                      <label className="edit-form-label" htmlFor={`${formId}-hours`}>
                        {uiText("supportHoursLabel")}
                      </label>
                      <input
                        id={`${formId}-hours`}
                        type="text"
                        className="edit-form-input"
                        value={draftHours}
                        onChange={(e) => {
                          setDraftHours(e.target.value);
                          setSavedNotice(false);
                        }}
                        data-testid="support-limit-hours"
                      />
                    </div>

                    <div className="edit-form-row edit-form-row--full">
                      <label className="edit-form-label" htmlFor={`${formId}-account`}>
                        {uiText("supportAccountLabel")}
                      </label>
                      <input
                        id={`${formId}-account`}
                        type="text"
                        className="edit-form-input"
                        placeholder={uiText("supportAccountPlaceholder")}
                        value={draftAccount}
                        onChange={(e) => {
                          setDraftAccount(e.target.value);
                          setSavedNotice(false);
                        }}
                        data-testid="support-limit-account"
                      />
                    </div>
                  </div>
                </div>

                {error && (
                  <div className="edit-form-error-banner" data-testid="support-validation-error">
                    {error}
                  </div>
                )}

                <div className="support-section">
                  <span className="support-section-title">{uiText("supportSavedHeading")}</span>
                  <div className="support-saved-box" data-testid="support-saved-limits">
                    <span>
                      {uiText("supportSavedSummary", {
                        mode: modeText,
                        cpu: state.limits.cpuSharePercent,
                        disk: state.limits.diskSpaceGb,
                        window: state.limits.windowSharePercent,
                        hours: state.limits.allowedHours,
                        account: state.limits.account || uiText("supportAccountDefaultValue"),
                      })}
                    </span>
                    {savedNotice && (
                      <span className="support-saved-notice" role="status" data-testid="support-saved-notice">
                        {uiText("supportSavedNotice")}
                      </span>
                    )}
                  </div>
                </div>

                <div className="support-section" data-testid="support-activity">
                  <span className="support-section-title">{uiText("supportActivityHeading")}</span>
                  <div className="support-activity-grid">
                    <div className="support-metric-card">
                      <span className="support-metric-label">{uiText("supportRunsLabel")}</span>
                      <span className="support-metric-value" data-testid="support-activity-runs">
                        {state.activity.runs}
                      </span>
                    </div>
                    <div className="support-metric-card">
                      <span className="support-metric-label">{uiText("supportTokensLabel")}</span>
                      <span className="support-metric-value" data-testid="support-activity-tokens">
                        {formatTokens(state.activity.tokens)}
                      </span>
                    </div>
                    <div className="support-metric-card">
                      <span className="support-metric-label">{uiText("supportWindowUsedLabel")}</span>
                      <span className="support-metric-value" data-testid="support-activity-window">
                        {uiText("supportWindowUsedValue", { percent: state.activity.windowShareUsedPercent })}
                      </span>
                    </div>
                  </div>
                </div>

                <div className="support-section" data-testid="support-dialog-bonus">
                  <span className="support-section-title">{uiText("supportBonusHeading")}</span>
                  <div className="support-bonus-card">
                    {paid ? (
                      <span className="support-bonus-hint" data-testid="support-paid-optional">
                        {uiText("supportPaidOptionalNote")}
                      </span>
                    ) : (
                      <>
                        <div className="support-bonus-meta">
                          <span data-testid="support-dialog-bonus-text">
                            {uiText("supportBonusDetail", { percent: bonusPercent })}
                          </span>
                          <span data-testid="support-dialog-bonus-months">
                            {uiText("supportBonusMonthsEarned", { months: state.bonus.freeMonthsEarned })}
                          </span>
                        </div>
                        <div
                          className="support-bonus-bar"
                          role="progressbar"
                          aria-label={uiText("supportBonusProgressLabel")}
                          aria-valuemin={0}
                          aria-valuemax={100}
                          aria-valuenow={bonusPercent}
                          data-testid="support-dialog-bonus-bar"
                        >
                          <div className="support-bonus-bar-fill" style={{ width: `${bonusPercent}%` }} />
                        </div>
                        <span className="support-bonus-hint">
                          {uiText("supportBonusRateHint", { target: state.bonus.targetWindowSharePercent })}
                        </span>
                      </>
                    )}
                  </div>
                </div>
              </div>

              <div className="edit-form-actions">
                <button
                  type="button"
                  className="edit-toolbar-btn"
                  data-testid="support-close"
                  onClick={handleClose}
                >
                  {uiText("supportClose")}
                </button>
                <button
                  type="submit"
                  className="edit-toolbar-btn edit-toolbar-btn--primary"
                  data-testid="support-save"
                >
                  {uiText("supportSave")}
                </button>
              </div>
            </form>
          </div>
        </AccessibleModal>
      )}
    </div>
  );
}

// @implements WID-163.render_support_control
export function render_support_control(props: SupportSpecEditorProps = {}) {
  return <SupportSpecEditor {...props} />;
}
