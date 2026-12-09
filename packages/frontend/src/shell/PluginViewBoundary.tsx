/**
 * @implements REQ-165 — a throwing plugin view shows an error state naming the
 * failing host method; the rest of the page keeps working.
 */
import React from "react";

type Props = { viewId: string; children: React.ReactNode };
type State = { error: Error | null };

/** Pulls the failing `window.__specEditor.*` member out of the message/stack. */
function failingMethod(e: Error): string {
  const text = `${e.message}\n${e.stack ?? ""}`;
  const m =
    text.match(/(?:host|atlas)\.(\w+)/) ??
    text.match(/(\w+) is not a function/) ??
    text.match(/(\w+)\(\) is not a function/);
  return m ? m[1] : "unknown";
}

export class PluginViewBoundary extends React.Component<Props, State> {
  state: State = { error: null };
  static getDerivedStateFromError(error: Error): State {
    return { error };
  }
  componentDidUpdate(prev: Props) {
    if (prev.viewId !== this.props.viewId && this.state.error) this.setState({ error: null });
  }
  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div role="alert" data-spec-id="WID-146" data-testid="plugin-view-error" style={{ padding: 16 }}>
        <strong>Plugin view “{this.props.viewId}” failed.</strong>
        <div>Host method: <code data-testid="plugin-view-error-method">{failingMethod(error)}</code></div>
        <pre style={{ whiteSpace: "pre-wrap" }}>{error.message}</pre>
      </div>
    );
  }
}
