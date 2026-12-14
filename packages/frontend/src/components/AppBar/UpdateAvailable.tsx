"use client";

/**
 * The header actions of the main page: while the server names a newer version,
 * «Update available» takes the place of the bug report action — or that same
 * place, first among the actions, when no extension registered one. In the free
 * version without a newer release, «Support spec-editor» holds that slot.
 *
 * @implements WID-162
 * @implements WID-163
 * @implements WID-027
 */
import { Fragment, useState } from "react";
import { createPortal } from "react-dom";
import { AccessibleModal } from "@/components/ui/AccessibleModal";
import { Button } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { usePluginsReady } from "@/shell/pluginLoader";
import { isReportBugAction } from "@/shell/registry";
import type { HeaderActionComponent } from "@/shell/types";
import { SupportSpecEditor } from "./SupportSpecEditor";
import { useWebUpdate, type UpdateStatus } from "./useWebUpdate";

const PROGRESS: Partial<Record<UpdateStatus["state"], string>> = {
  waiting: "updateStateWaiting",
  updating: "updateStateUpdating",
  restarting: "updateStateRestarting",
};

// @implements WID-162.show_update_button
// @implements WID-163.render_support_control
export function HeaderActions({ actions }: { actions: HeaderActionComponent[] }) {
  const update = useWebUpdate();
  const pluginsReady = usePluginsReady();
  const [open, setOpen] = useState(false);
  const available = !!(update.status?.newer || update.target);

  const items = actions.map((Action, i) => <Action key={i} />);
  const reportAt = actions.findIndex(isReportBugAction);
  if (available) {
    const button = (
      <Fragment key="update">
        <button
          type="button"
          className="toolbar-btn toolbar-btn-update"
          data-spec-id="WID-162"
          data-testid="update-available-button"
          data-tip="A newer spec-editor is released. Opens the update confirmation."
          onClick={() => setOpen(true)}
        >
          {uiText("updateAvailable")}
        </button>
        {open &&
          update.status &&
          createPortal(
            <UpdateDialog {...update} status={update.status} onClose={() => setOpen(false)} />,
            document.body,
          )}
      </Fragment>
    );
    items.splice(Math.max(reportAt, 0), reportAt < 0 ? 0 : 1, button);
  } else if (reportAt < 0 && pluginsReady) {
    items.splice(0, 0, <SupportSpecEditor key="support" />);
  }
  return (
    <>
      {items}
      {update.updatedTo && !available && (
        <span className="update-done" role="status" data-testid="update-done">
          {uiText("updateDone", { version: update.updatedTo })}
        </span>
      )}
    </>
  );
}

type DialogProps = Pick<ReturnType<typeof useWebUpdate>, "target" | "offline" | "start"> & {
  status: UpdateStatus;
  onClose: () => void;
};

function UpdateDialog({ status, target, offline, start, onClose }: DialogProps) {
  const version = target ?? status.newer ?? "";
  const work = status.running_work ?? [];
  const commands = status.commands ?? [];
  const progress = target ? (offline ? "updateReconnecting" : PROGRESS[status.state]) : undefined;
  // Commands without a failed run mean a self-update cannot work here.
  const canStart = !target && (status.state === "failed" || commands.length === 0);
  const canSkipWait = (canStart && work.length > 0) || (!!target && status.state === "waiting");
  return (
    <div data-spec-id="WID-162">
      <AccessibleModal labelledBy="update-title" onDismiss={onClose}>
      <div className="edit-modal-header">
        <span id="update-title" className="edit-modal-title">{uiText("updateTitle")}</span>
        <button type="button" className="edit-modal-close" aria-label={uiText("updateClose")} onClick={onClose}>
          ×
        </button>
      </div>
      <div className="edit-modal-body update-dialog-body" data-testid="update-dialog">
        <div>{uiText("updateInstalled")}: <strong data-testid="update-installed">{status.installed}</strong></div>
        <div>{uiText("updateNewer")}: <strong data-testid="update-newer">{version}</strong></div>
        {status.notes_url && (
          <a href={status.notes_url} target="_blank" rel="noreferrer">{uiText("updateNotes")}</a>
        )}
        <p>{uiText("updateEffects")}</p>
        {work.length > 0 && (
          <div data-testid="update-running-work">
            {uiText("updateRunningWork")}
            <ul>{work.map((line) => <li key={line}>{line}</li>)}</ul>
          </div>
        )}
        {progress && <p role="status" data-testid="update-progress">{uiText(progress)}</p>}
        {status.message && <p role="alert" data-testid="update-message">{status.message}</p>}
        {status.output && <pre data-testid="update-output">{status.output}</pre>}
        {commands.length > 0 && (
          <div>
            {uiText("updateRunCommands")}
            <pre data-testid="update-commands">{commands.join("\n")}</pre>
          </div>
        )}
      </div>
      <div className="bp-confirm-actions">
        <Button onClick={onClose}>{uiText("updateClose")}</Button>
        {canStart && (
          <Button variant="primary" data-testid="update-confirm" onClick={() => void start(version, false)}>
            {uiText(work.length > 0 ? "updateWhenIdle" : "updateConfirm")}
          </Button>
        )}
        {canSkipWait && (
          <Button data-testid="update-now" onClick={() => void start(version, true)}>
            {uiText("updateNow")}
          </Button>
        )}
      </div>
    </AccessibleModal>
    </div>
  );
}
