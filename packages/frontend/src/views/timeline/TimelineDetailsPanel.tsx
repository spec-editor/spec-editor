"use client";

/**
 * @implements WID-041
 *
 * Click-to-pin details panel: unlike the hover card, it stays open until
 * `onClose` is invoked explicitly (a stray mouse move elsewhere must not
 * dismiss it), and additionally lists links into the Deliver inspector for
 * the element's related objects. Focus moves to the close button whenever
 * `details` changes — both on first open and when a click on another marker
 * swaps the panel's content — so keyboard/screen-reader users land on the
 * new content instead of it updating silently behind an unmoved focus.
 */
import { useEffect, useRef, type ReactNode } from "react";
import { useModelFormatter } from "./modelFormatter";
import { renderDetailFields, type TimelineElementDetails } from "./timelineDetails";

export interface TimelineDetailsPanelProps {
  details: TimelineElementDetails;
  onClose: () => void;
  /** Extra content under the fields — e.g. a run's log, changes, cost and
   * model (`TimelineRunDetails`). */
  children?: ReactNode;
  /** False when `children` already show the key facts (a run's details). */
  showFields?: boolean;
}

export function TimelineDetailsPanel({ details, onClose, children, showFields = true }: TimelineDetailsPanelProps) {
  const formatModel = useModelFormatter();
  const fields = renderDetailFields(details, formatModel);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    closeButtonRef.current?.focus();
  }, [details.id]);

  return (
    <div
      className="timeline-details-panel"
      data-spec-id="WID-041"
      role="complementary"
      aria-label="Timeline element details"
    >
      <div className="timeline-details-panel-header">
        <span className="timeline-details-panel-title">{details.what}</span>
        <button
          ref={closeButtonRef}
          type="button"
          className="timeline-details-panel-close"
          onClick={onClose}
          aria-label="Close details panel"
        >
          ×
        </button>
      </div>
      {showFields && fields.map((field) => (
        <div key={field.label} className="timeline-details-panel-row">
          <span className="timeline-details-panel-label">{field.label}</span>
          <span className="timeline-details-panel-value">{field.value}</span>
        </div>
      ))}
      {children}
      {details.links && details.links.length > 0 && (
        <div className="timeline-details-panel-links">
          {details.links.map((link) => (
            <a
              key={link.label}
              href={link.href ?? "#"}
              className="timeline-details-panel-link"
              onClick={(e) => {
                if (link.onOpen) {
                  e.preventDefault();
                  link.onOpen();
                }
              }}
            >
              {link.label}
            </a>
          ))}
        </div>
      )}
    </div>
  );
}
