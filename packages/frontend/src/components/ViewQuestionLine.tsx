"use client";

/**
 * ViewQuestionLine — the one line in the shell header row: the question the view
 * answers (English, from the UI presentation catalog) and, where the view has
 * one, its main number.
 *
 * @implements CON-149
 */
import { uiText } from "@/config/uiPresentation";

export function viewQuestionText(viewId: string): string {
  const key = `viewQuestion.${viewId}`;
  const question = uiText(key);
  return question === key ? uiText("viewQuestionDefault") : question;
}

export function ViewQuestionLine({ viewId, mainNumber }: { viewId: string; mainNumber?: { label: string; value: string | number } }) {
  return (
    <p className="view-question-line" data-testid="view-question-line" data-spec-id="CON-149" data-view-id={viewId}>
      {viewQuestionText(viewId)}
      {mainNumber ? <strong className="view-question-number">{` ${uiText("viewQuestionNumber", mainNumber)}`}</strong> : null}
    </p>
  );
}
