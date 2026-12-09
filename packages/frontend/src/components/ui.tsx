"use client";

/**
 * The reusable Loading / Error / Empty states (WID-011) every view shows
 * instead of rolling its own placeholder.
 *
 * @implements CON-020 — a loading indicator is a temporary state: after the
 * limit declared in `config/ui-presentation.json`
 * (`loading.timeoutMs`, 10 seconds by default) `LoadingState` stops
 * spinning and shows a timeout error naming the data source, with a retry
 * button that re-runs the request through `onRetry` — no page reload. An
 * indefinite spinner is therefore impossible in any section that uses this
 * component.
 * @implements REQ-055 — the default captions come from the presentation
 * config's single interface language, not from literals here.
 */
import { useEffect, useState, type ButtonHTMLAttributes, type InputHTMLAttributes } from "react";
import { LOADING_TIMEOUT_MS, uiText } from "@/config/uiPresentation";

interface LoadingStateProps {
  message?: string;
  /**
   * Human-readable name of the source being waited on, shown in the timeout
   * error so the reader knows what did not answer.
   */
  source?: string;
  /**
   * Re-runs the request that is loading. Given, the timeout state offers a
   * retry button; omitted, it shows the timeout error alone (a view that
   * cannot retry in place still must not spin forever).
   */
  onRetry?: () => void;
  /** Overrides the configured limit; `0` disables the timeout. */
  timeoutMs?: number;
}
interface ErrorBannerProps {
  message: string;
  hint?: string;
  onRetry?: () => void;
}
interface EmptyStateProps {
  message?: string;
}

export function LoadingState({
  message = uiText("loading"),
  source,
  onRetry,
  timeoutMs = LOADING_TIMEOUT_MS,
}: LoadingStateProps) {
  const [timedOut, setTimedOut] = useState(false);
  // Bumped by the retry button so the limit starts over for the new attempt.
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!(timeoutMs > 0)) return;
    setTimedOut(false);
    const timer = setTimeout(() => setTimedOut(true), timeoutMs);
    return () => clearTimeout(timer);
  }, [timeoutMs, attempt]);

  if (timedOut) {
    return (
      <div className="loading-state loading-state--timeout" data-spec-id="WID-011">
        <div className="error-state" data-spec-id="CON-020" data-testid="loading-timeout">
          <p>⚠️ {uiText("loadingTimeoutTitle")}</p>
          <p className="hint">
            {uiText("loadingTimeoutBody", {
              source: source ?? uiText("loadingTimeoutUnknownSource"),
              seconds: Math.round(timeoutMs / 1000),
            })}
          </p>
          {onRetry && (
            <button
              className="toolbar-btn"
              onClick={() => {
                setAttempt((n) => n + 1);
                onRetry();
              }}
            >
              {uiText("retry")}
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="loading-state" data-spec-id="WID-011">
      <div className="spinner" />
      <p>{message}</p>
    </div>
  );
}

export function ErrorBanner({ message, hint, onRetry }: ErrorBannerProps) {
  return (
    <div className="error-state" data-spec-id="WID-011">
      <p>⚠️ {message}</p>
      {hint && <p className="hint">{hint}</p>}
      {onRetry && (
        <button className="toolbar-btn" onClick={onRetry}>
          {uiText("retry")}
        </button>
      )}
    </div>
  );
}

export function EmptyState({ message = uiText("empty") }: EmptyStateProps) {
  return (
    <div className="empty-state" data-spec-id="WID-011">
      <p>{message}</p>
    </div>
  );
}

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "default" | "primary" | "danger";
};

/**
 * @implements COM-356 — the app's styled button: the dark-theme toolbar
 * look and the page's single font stack, never the browser's default
 * white button.
 */
export function Button({ variant = "default", className, type = "button", ...rest }: ButtonProps) {
  const variantClass = variant === "default" ? "" : ` edit-toolbar-btn--${variant}`;
  return (
    <button
      type={type}
      className={`edit-toolbar-btn${variantClass}${className ? ` ${className}` : ""}`}
      {...rest}
    />
  );
}

type DateTimeInputProps = Omit<InputHTMLAttributes<HTMLInputElement>, "type" | "onChange"> & {
  value: string;
  onChange: (value: string) => void;
};

/**
 * @implements COM-356 — the app's styled date/time input (`.ui-date-input`
 * in globals.css): dark input background, app border and font stack, dark
 * native picker — never a bare white `datetime-local` field.
 */
export function DateTimeInput({ value, onChange, className, ...rest }: DateTimeInputProps) {
  return (
    <input
      type="datetime-local"
      className={`ui-date-input${className ? ` ${className}` : ""}`}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      {...rest}
    />
  );
}

interface NoObservationsStateProps {
  /** The observation window the view found nothing in, e.g. `"24h"`. */
  window: string;
}

/**
 * @implements COM-510
 *
 * A run-time view (time axis) with a window genuinely empty of
 * observations shows this — the reason ("no observations for the window"), not
 * `LoadingState`'s spinner (which is for data still in flight, not data
 * that arrived and was empty).
 */
export function NoObservationsState({ window }: NoObservationsStateProps) {
  return (
    <div className="empty-state" data-testid="no-observations-state">
      <p>{uiText("noObservationsForWindow", { window })}</p>
    </div>
  );
}
