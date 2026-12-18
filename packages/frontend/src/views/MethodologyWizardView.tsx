"use client";

/**
 * MethodologyWizardView — Design × Text start-time methodology selection wizard.
 * Users describe the product in words and/or point at a repository to receive a
 * proposed methodology with reasons for its topics for human confirmation.
 *
 * @implements WID-169
 * @implements WID-169.render_methodology_wizard
 */
import { useRef, useState, type FormEvent } from "react";
import { useMcp } from "@/mcp/McpContext";
import { EmptyState, ErrorBanner, LoadingState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import type { ViewComponentProps } from "@/shell/types";

export interface MethodologyTopicProposal {
  name: string;
  title: string;
  description?: string;
  element_types: string[];
  reason: string;
}

export interface ProposedMethodology {
  name: string;
  title: string;
  description: string;
  domain: string;
  industry?: string;
  language: string;
  score: number;
  paid?: boolean;
  price_usd?: number;
  reasons: string[];
  topics: MethodologyTopicProposal[];
}

export interface MethodologyAlternative {
  name: string;
  title: string;
  description?: string;
  domain?: string;
  industry?: string;
  score: number;
  paid?: boolean;
  price_usd?: number;
  reasons: string[];
}

export interface ProposeStartMethodologyResponse {
  status: string;
  error?: string;
  source?: "catalog" | "generated";
  input_mode?: "description" | "repository" | "both" | "default";
  product_description?: string;
  repository_path?: string;
  repository_signals?: string[];
  proposed_methodology?: ProposedMethodology;
  alternatives?: MethodologyAlternative[];
  requires_confirmation?: boolean;
}

export interface MethodologyWizardViewProps extends Partial<ViewComponentProps> {
  onConfirm?: (
    methodologyName: string,
    proposal: ProposeStartMethodologyResponse,
  ) => void;
}

// @implements WID-169
// @implements WID-169.render_methodology_wizard
export function MethodologyWizardView(props: MethodologyWizardViewProps = {}) {
  const { onConfirm } = props;
  const mcp = useMcp();

  const [productDescription, setProductDescription] = useState("");
  const [repositoryPath, setRepositoryPath] = useState("");
  const [useGenerator, setUseGenerator] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [proposal, setProposal] = useState<ProposeStartMethodologyResponse | null>(null);
  const [confirmedName, setConfirmedName] = useState<string | null>(null);
  const requestSeqRef = useRef(0);

  const runProposal = async (
    desc: string,
    repo: string,
    generatorEnabled: boolean,
  ) => {
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setError(null);
    setValidationError(null);
    setConfirmedName(null);

    try {
      const response = await mcp.callToolJson<ProposeStartMethodologyResponse>(
        "propose_start_methodology",
        {
          product_description: desc,
          repository_path: repo,
          use_generator: generatorEnabled,
        },
      );
      if (seq !== requestSeqRef.current) return;
      if (response.status === "error" || !response.proposed_methodology) {
        setProposal(null);
        setError(response.error || uiText("methodologyWizardErrorFallback"));
      } else {
        setProposal(response);
      }
    } catch (err: unknown) {
      if (seq !== requestSeqRef.current) return;
      setProposal(null);
      setError(
        err instanceof Error ? err.message : uiText("methodologyWizardErrorFallback"),
      );
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmedDesc = productDescription.trim();
    const trimmedRepo = repositoryPath.trim();
    if (!trimmedDesc && !trimmedRepo) {
      setValidationError(uiText("methodologyWizardValidationEmpty"));
      return;
    }
    void runProposal(trimmedDesc, trimmedRepo, useGenerator);
  };

  const handleRetry = () => {
    const trimmedDesc = productDescription.trim();
    const trimmedRepo = repositoryPath.trim();
    if (!trimmedDesc && !trimmedRepo) return;
    void runProposal(trimmedDesc, trimmedRepo, useGenerator);
  };

  const handleReset = () => {
    requestSeqRef.current += 1;
    setProductDescription("");
    setRepositoryPath("");
    setUseGenerator(false);
    setLoading(false);
    setError(null);
    setValidationError(null);
    setProposal(null);
    setConfirmedName(null);
  };

  const handleConfirm = () => {
    const proposed = proposal?.proposed_methodology;
    if (!proposed || !proposal) return;
    setConfirmedName(proposed.title || proposed.name);
    onConfirm?.(proposed.name, proposal);
  };

  const proposed = proposal?.proposed_methodology ?? null;
  const topics = proposed?.topics ?? [];
  const signals = proposal?.repository_signals ?? [];
  const alternatives = proposal?.alternatives ?? [];

  return (
    <div
      className="methodology-wizard"
      data-testid="view-methodology-wizard"
      data-spec-id="WID-169"
      data-loading={loading ? "true" : "false"}
      aria-busy={loading}
    >
      <header className="methodology-wizard-header">
        <h2 className="methodology-wizard-title">
          {uiText("methodologyWizardTitle")}
        </h2>
        <p className="methodology-wizard-subtitle">
          {uiText("methodologyWizardSubtitle")}
        </p>
      </header>

      <form
        className="methodology-wizard-form"
        data-testid="methodology-wizard-form"
        onSubmit={handleSubmit}
      >
        <div className="methodology-wizard-field">
          <label
            className="methodology-wizard-label"
            htmlFor="methodology-wizard-description"
          >
            {uiText("methodologyWizardDescriptionLabel")}
          </label>
          <textarea
            id="methodology-wizard-description"
            className="methodology-wizard-textarea"
            data-testid="methodology-wizard-description"
            placeholder={uiText("methodologyWizardDescriptionPlaceholder")}
            value={productDescription}
            onChange={(event) => {
              setProductDescription(event.target.value);
              if (validationError) setValidationError(null);
            }}
          />
        </div>

        <div className="methodology-wizard-field">
          <label
            className="methodology-wizard-label"
            htmlFor="methodology-wizard-repository"
          >
            {uiText("methodologyWizardRepositoryLabel")}
          </label>
          <input
            id="methodology-wizard-repository"
            type="text"
            className="methodology-wizard-input"
            data-testid="methodology-wizard-repository"
            placeholder={uiText("methodologyWizardRepositoryPlaceholder")}
            value={repositoryPath}
            onChange={(event) => {
              setRepositoryPath(event.target.value);
              if (validationError) setValidationError(null);
            }}
          />
        </div>

        <label className="methodology-wizard-toggle">
          <input
            type="checkbox"
            data-testid="methodology-wizard-use-generator"
            checked={useGenerator}
            onChange={(event) => setUseGenerator(event.target.checked)}
          />
          <span>{uiText("methodologyWizardUseGenerator")}</span>
        </label>

        {validationError && (
          <div
            className="methodology-wizard-validation"
            data-testid="methodology-wizard-validation-error"
            role="alert"
          >
            {validationError}
          </div>
        )}

        <div className="methodology-wizard-actions">
          <button
            type="submit"
            className="methodology-wizard-submit"
            data-testid="methodology-wizard-submit"
            disabled={loading}
          >
            {loading
              ? uiText("methodologyWizardSubmitting")
              : uiText("methodologyWizardSubmit")}
          </button>
          {(productDescription || repositoryPath || proposal || error) && (
            <button
              type="button"
              className="toolbar-btn"
              data-testid="methodology-wizard-reset"
              onClick={handleReset}
            >
              {uiText("methodologyWizardReset")}
            </button>
          )}
        </div>
      </form>

      {error ? (
        <ErrorBanner
          message={error}
          hint={uiText("traceMapMcpHint")}
          onRetry={handleRetry}
        />
      ) : loading ? (
        <LoadingState
          message={uiText("methodologyWizardLoading")}
          source={uiText("methodologyWizardSource")}
          onRetry={handleRetry}
        />
      ) : proposed ? (
        <section
          className="methodology-wizard-proposal"
          data-testid="methodology-wizard-proposal"
          data-methodology-name={proposed.name}
        >
          <div className="methodology-wizard-proposal-header">
            <div className="methodology-wizard-proposal-heading">
              <span className="methodology-wizard-proposal-eyebrow">
                {uiText("methodologyWizardProposedHeading")}
              </span>
              <h3
                className="methodology-wizard-proposal-name"
                data-testid="methodology-wizard-proposed-name"
              >
                {proposed.title || proposed.name}
              </h3>
              {proposed.description && (
                <p
                  className="methodology-wizard-proposal-desc"
                  data-testid="methodology-wizard-proposed-description"
                >
                  {proposed.description}
                </p>
              )}
            </div>
            <div className="methodology-wizard-badges">
              <span
                className="methodology-wizard-badge methodology-wizard-badge--accent"
                data-testid="methodology-wizard-source-badge"
              >
                {proposal?.source === "generated"
                  ? uiText("methodologyWizardSourceGenerated")
                  : uiText("methodologyWizardSourceCatalog")}
              </span>
              {proposed.domain && (
                <span
                  className="methodology-wizard-badge"
                  data-testid="methodology-wizard-domain-badge"
                >
                  {proposed.domain}
                </span>
              )}
              {proposed.language && (
                <span className="methodology-wizard-badge">
                  {proposed.language}
                </span>
              )}
            </div>
          </div>

          {proposed.reasons.length > 0 && (
            <ul
              className="methodology-wizard-reasons"
              data-testid="methodology-wizard-reasons"
            >
              {proposed.reasons.map((reason, idx) => (
                <li key={`${idx}-${reason}`}>{reason}</li>
              ))}
            </ul>
          )}

          {signals.length > 0 && (
            <div
              className="methodology-wizard-signals"
              data-testid="methodology-wizard-signals"
            >
              <h4 className="methodology-wizard-section-title">
                {uiText("methodologyWizardSignalsHeading")}
              </h4>
              <ul className="methodology-wizard-signals-list">
                {signals.map((sig, idx) => (
                  <li key={`${idx}-${sig}`}>{sig}</li>
                ))}
              </ul>
            </div>
          )}

          <div className="methodology-wizard-topics-section">
            <h4 className="methodology-wizard-section-title">
              {uiText("methodologyWizardTopicsHeading")}
            </h4>
            {topics.length === 0 ? (
              <EmptyState message={uiText("methodologyWizardNoTopics")} />
            ) : (
              <div
                className="methodology-wizard-topics"
                data-testid="methodology-wizard-topics"
              >
                {topics.map((topic) => (
                  <article
                    key={topic.name}
                    className="methodology-wizard-topic-card"
                    data-testid="methodology-wizard-topic-card"
                    data-topic-name={topic.name}
                  >
                    <header className="methodology-wizard-topic-header">
                      <h5
                        className="methodology-wizard-topic-title"
                        data-testid="methodology-wizard-topic-title"
                      >
                        {topic.title}
                      </h5>
                      <span className="methodology-wizard-topic-key">
                        {topic.name}
                      </span>
                    </header>
                    <p
                      className="methodology-wizard-topic-reason"
                      data-testid="methodology-wizard-topic-reason"
                    >
                      {topic.reason}
                    </p>
                    {topic.element_types.length > 0 && (
                      <div className="methodology-wizard-topic-types">
                        {topic.element_types.map((et) => (
                          <span
                            key={et}
                            className="methodology-wizard-topic-type"
                          >
                            {et}
                          </span>
                        ))}
                      </div>
                    )}
                  </article>
                ))}
              </div>
            )}
          </div>

          {alternatives.length > 0 && (
            <div
              className="methodology-wizard-alternatives"
              data-testid="methodology-wizard-alternatives"
            >
              <h4 className="methodology-wizard-section-title">
                {uiText("methodologyWizardAlternativesHeading")}
              </h4>
              <div className="methodology-wizard-alt-list">
                {alternatives.map((alt) => (
                  <div
                    key={alt.name}
                    className="methodology-wizard-alt-card"
                    data-testid="methodology-wizard-alt-card"
                  >
                    <span className="methodology-wizard-alt-name">
                      {alt.title || alt.name}
                    </span>
                    {alt.domain && (
                      <span className="methodology-wizard-alt-meta">
                        {alt.domain}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {confirmedName ? (
            <div
              className="methodology-wizard-confirmed"
              data-testid="methodology-wizard-confirmed"
              role="status"
            >
              <span>
                {uiText("methodologyWizardConfirmedBanner", {
                  name: confirmedName,
                })}
              </span>
              <button
                type="button"
                className="toolbar-btn"
                data-testid="methodology-wizard-change"
                onClick={() => setConfirmedName(null)}
              >
                {uiText("methodologyWizardChangeSelection")}
              </button>
            </div>
          ) : (
            <div className="methodology-wizard-confirm-bar">
              <p className="methodology-wizard-confirm-note">
                {uiText("methodologyWizardConfirmationNote")}
              </p>
              <button
                type="button"
                className="methodology-wizard-submit"
                data-testid="methodology-wizard-confirm"
                onClick={handleConfirm}
              >
                {uiText("methodologyWizardConfirmButton")}
              </button>
            </div>
          )}
        </section>
      ) : null}
    </div>
  );
}

// @implements WID-169
// @implements WID-169.render_methodology_wizard
export function render_methodology_wizard(
  props: MethodologyWizardViewProps = {},
) {
  return <MethodologyWizardView {...props} />;
}
