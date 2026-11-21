"use client";

import { useId, useRef, useState, type FormEvent } from "react";
import {
  downloadWordPreview,
  message,
  mutate,
  PortalError,
  remove,
} from "../../lib/api";
import {
  fieldEditorOptions,
  proposal,
  version,
  type Proposal,
  type ReviewChoice,
  type ReviewField,
  type ReviewGroup,
} from "../../lib/contract";
import {
  ConfirmAction,
  DateLabel,
  ErrorMessage,
  Icon,
  jobError,
  Status,
} from "../../lib/ui";
import { useSubmit } from "../../lib/use-submit";
import { FieldEditorDialog, type FieldEdit } from "./field-editor";

import { DocumentView, type DocumentLocation } from "./document-view";
import { FieldOutline } from "./field-outline";
import { editorSections, type FieldDestination } from "./field-sections";

function reviewLocations(review: Proposal) {
  const fields = new Map<string, { field: ReviewField; section: string[] }>();
  const sections = new Map<string, string[]>();

  function collect(
    items: ReviewField[],
    groups: ReviewGroup[],
    section: string[]
  ) {
    for (const field of items) {
      const headings =
        review.mapping?.document_outline?.fields[field.field_id]?.headings;
      fields.set(field.field_id, {
        field,
        section: headings?.length
          ? headings.map(({ label }) => label)
          : section,
      });
    }
    for (const group of groups) {
      const nested = [...section, group.context];
      sections.set(group.group_id, nested);
      collect(group.fields, group.groups, nested);
    }
  }

  if (review.mapping) collect(review.mapping.fields, review.mapping.groups, []);
  return { fields, sections };
}

function offeredLocations(review: Proposal) {
  const fields = new Map<string, Map<string, ReviewChoice>>();
  for (const { field_id, choices } of [
    ...review.issues,
    ...(review.editable_targets ?? []),
  ]) {
    if (!field_id || !choices.length) continue;
    const locations = fields.get(field_id) ?? new Map<string, ReviewChoice>();
    for (const choice of choices) locations.set(choice.id, choice);
    fields.set(field_id, locations);
  }
  return fields;
}

function ChoiceEditor({
  fieldLabel,
  choices,
  disabled,
  selected,
  select,
  save,
}: {
  fieldLabel: string;
  choices: ReviewChoice[];
  disabled: boolean;
  selected: string;
  select: (id: string, label: string) => void;
  save: (choiceId: string) => void;
}) {
  const group = useId();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (selected && !disabled) save(selected);
  }

  return (
    <form className="location-editor" onSubmit={submit}>
      <fieldset disabled={disabled}>
        <legend>
          Choose a Word location{fieldLabel ? ` for ${fieldLabel}` : ""}
        </legend>
        {choices.map(({ id, context }) => (
          <label key={id}>
            <input
              type="radio"
              name={group}
              value={id}
              checked={selected === id}
              onChange={() => select(id, context)}
            />
            <span className="word-context">{context}</span>
          </label>
        ))}
        <button disabled={!selected}>Save and check</button>
        {selected && (
          <button type="button" onClick={() => select("", "")}>
            Cancel location change
          </button>
        )}
      </fieldset>
    </form>
  );
}

const reviewErrors = new Map([
  [
    "invalid_mapping_choice",
    "This Word location is no longer available. Choose an offered location and try again.",
  ],
  [
    "template_analysis_not_retryable",
    "Analysis can no longer retry the saved upload. Check the current proposal status.",
  ],
  ["template_mapping_blocked", "Resolve the mapping blockers and try again."],
  [
    "template_not_reviewable",
    "This proposal is no longer ready for review. Check its current status.",
  ],
]);

export function ProposalReview({
  review,
  refresh,
  updateProposal,
  proposalDeleted,
}: {
  review: Proposal;
  refresh: () => Promise<boolean>;
  updateProposal: (review: Proposal) => void;
  proposalDeleted: (id: string) => void;
}) {
  const transaction = useSubmit();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [progress, setProgress] = useState("");
  const [needsReload, setNeedsReload] = useState(false);
  const [viewLocation, setViewLocation] = useState<DocumentLocation>();
  const [pendingLocation, setPendingLocation] = useState<{
    revision: number;
    fieldId: string;
    choiceId: string;
    label: string;
  }>();
  const activeChoice =
    pendingLocation?.revision === review.revision ? pendingLocation : undefined;
  const [fieldEdit, setFieldEdit] = useState<FieldEdit>();
  const heading = useRef<HTMLHeadingElement>(null);
  const deleteRevision = useRef(review.revision);
  const fieldTrigger = useRef<HTMLElement | null>(null);

  function openField(edit: FieldEdit) {
    fieldTrigger.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    if (edit.kind !== "add")
      setViewLocation({
        id: "field-" + edit.field.field_id,
        label: edit.field.label,
      });
    setFieldEdit(edit);
  }

  function closeField() {
    setFieldEdit(undefined);
    requestAnimationFrame(() =>
      (fieldTrigger.current?.isConnected
        ? fieldTrigger.current
        : heading.current
      )?.focus()
    );
  }
  const path = `/templates/${encodeURIComponent(review.proposal_id)}`;
  const reviewable = review.review_state === "reviewable";
  const canRetry =
    review.review_state === "pending" &&
    review.analysis_state === "failed" &&
    review.can_retry_analysis;
  const disabled = transaction.busy || needsReload;
  const blockers = review.issues.filter(
    (item) => item.severity === "blocking"
  ).length;
  const warnings = review.issues.length - blockers;
  const orderedIssues = [...review.issues].sort(
    (a, b) =>
      Number(b.severity === "blocking") - Number(a.severity === "blocking")
  );

  async function reload() {
    const refreshed = await refresh();
    setNeedsReload(!refreshed);
    return refreshed;
  }

  function act(
    pendingLabel: string,
    success: string,
    operation: () => Promise<unknown>
  ) {
    void transaction.run(async () => {
      heading.current?.focus();
      setError("");
      setNotice("");
      setProgress(pendingLabel);
      try {
        const result = await operation();
        setNotice(typeof result === "string" ? result : success);
      } catch (failure) {
        const actionError =
          failure instanceof PortalError && reviewErrors.get(failure.code);
        if (
          failure instanceof PortalError &&
          failure.code === "template_proposal_changed"
        ) {
          const refreshed = await reload();
          setError(
            refreshed
              ? "Another Manager saved this review. Review the current choices before trying again."
              : "This review changed. Reload the proposal to see the current choices."
          );
        } else if (actionError) {
          await reload();
          setError(actionError);
        } else {
          setError(message(failure));
        }
      } finally {
        setProgress("");
      }
    });
  }

  const locations = reviewLocations(review);
  const available = offeredLocations(review);
  const currentEdit =
    fieldEdit && fieldEdit.kind !== "add"
      ? {
          ...fieldEdit,
          field:
            locations.fields.get(fieldEdit.field.field_id)?.field ??
            fieldEdit.field,
        }
      : fieldEdit;
  const issueEditors = new Map<string, number>();
  orderedIssues.forEach(({ field_id }, index) => {
    if (field_id && available.has(field_id) && !issueEditors.has(field_id)) {
      issueEditors.set(field_id, index);
    }
  });

  function choiceEditor(fieldId: string) {
    const choices = available.get(fieldId);
    if (!reviewable || !choices) return null;
    return (
      <ChoiceEditor
        key={`${fieldId}:${review.revision}`}
        fieldLabel={locations.fields.get(fieldId)?.field.label ?? ""}
        choices={[...choices.values()]}
        disabled={disabled}
        selected={
          activeChoice?.fieldId === fieldId ? activeChoice.choiceId : ""
        }
        select={(choiceId, label) => {
          setPendingLocation(
            choiceId
              ? { revision: review.revision, fieldId, choiceId, label }
              : undefined
          );
          setViewLocation({
            id: "field-" + fieldId,
            label: choiceId
              ? label
              : (locations.fields.get(fieldId)?.field.label ??
                "Selected field"),
            reveal: !!choiceId,
          });
        }}
        save={(choiceId) =>
          act(
            "Checking mapping…",
            "Mapping correction saved and checked.",
            async () => {
              updateProposal(
                await mutate(path + "/mapping", proposal, {
                  method: "PATCH",
                  body: {
                    expected_revision: review.revision,
                    field_id: fieldId,
                    choice_id: choiceId,
                  },
                })
              );
            }
          )
        }
      />
    );
  }

  function inlineEditor(fieldId: string) {
    const field = locations.fields.get(fieldId)?.field;
    if (
      !field ||
      !reviewable ||
      issueEditors.has(fieldId) ||
      !available.has(fieldId)
    )
      return null;
    return (
      <dd>
        <details className="field-correction">
          <summary>Change location for {field.label}</summary>
          {choiceEditor(fieldId)}
        </details>
      </dd>
    );
  }

  function moveField(field: ReviewField, destination: FieldDestination) {
    void act("Checking destination…", "", async () => {
      const options = await mutate(path + "/field-editor", fieldEditorOptions, {
        method: "POST",
        body: { expected_revision: review.revision, field_id: field.field_id },
      });
      const section = editorSections(options, destination).find(
        ({ id }) => id === destination.id
      );
      if (!section) {
        setError(
          `${field.label} cannot move to ${destination.label}. Choose a section offered in the field editor.`
        );
        return;
      }
      if (section.choices.length !== 1) {
        openField({ kind: "move", field, destination });
        return;
      }
      const updated = await mutate(path + "/fields", proposal, {
        method: "PATCH",
        body: {
          expected_revision: review.revision,
          change: {
            kind: "edit",
            field_id: field.field_id,
            label: field.label,
            description: field.description,
            source: field.source,
            group_id: section.groupId,
            choice_id: section.choices[0].id,
          },
        },
      });
      updateProposal(updated);
      return `${field.label} moved to ${section.label}.`;
    });
  }

  function editButton(field: ReviewField) {
    return (
      <button
        type="button"
        className="field-edit-trigger"
        aria-label={`Edit field ${field.label}`}
        disabled={disabled}
        onClick={() => openField({ kind: "edit", field })}
      >
        Edit field
      </button>
    );
  }

  return (
    <article className="surface proposal">
      <div className="title-row proposal-heading">
        <h3 tabIndex={-1} ref={heading}>
          {review.filename}
        </h3>
        <div className="actions">
          <div role="status">
            {review.review_state === "pending" && review.analysis_state ? (
              <Status state={review.analysis_state} />
            ) : (
              <span
                className={`status ${reviewable && blockers ? "failed" : review.review_state === "confirmed" ? "succeeded" : ""}`}
              >
                {review.review_state === "reviewable"
                  ? blockers
                    ? "Needs changes"
                    : "Ready for review"
                  : review.review_state === "confirmed"
                    ? "Confirmed"
                    : "Canceled"}
              </span>
            )}
          </div>
          {review.review_state === "confirmed" ? (
            <a href="#version-history">View version history</a>
          ) : (
            <ConfirmAction
              label="Delete proposal"
              cancelLabel="Keep proposal"
              pendingLabel="Deleting proposal…"
              description={`Permanently delete ${review.filename} and its saved Word source and mapping. Any pending analysis will stop.`}
              disabled={disabled}
              onOpen={() => {
                deleteRevision.current = review.revision;
              }}
              onConfirm={async () => {
                try {
                  await remove(path, "DELETE", {
                    expected_revision: deleteRevision.current,
                  });
                } catch (failure) {
                  if (
                    failure instanceof PortalError &&
                    (failure.code === "template_proposal_changed" ||
                      failure.code === "template_already_confirmed")
                  ) {
                    void refresh();
                    throw new Error(
                      failure.code === "template_proposal_changed"
                        ? "This proposal changed. Close this dialog and review the current proposal before deleting."
                        : failure.message,
                      { cause: failure }
                    );
                  }
                  throw failure;
                }
              }}
              afterConfirm={() => proposalDeleted(review.proposal_id)}
            />
          )}
        </div>
      </div>
      <ErrorMessage>{error}</ErrorMessage>
      {currentEdit && reviewable && (
        <FieldEditorDialog
          edit={currentEdit}
          review={review}
          path={path}
          refresh={reload}
          close={closeField}
          saved={(updated, confirmation, location) => {
            setViewLocation(location);
            setFieldEdit(undefined);
            updateProposal(updated);
            setError("");
            setNotice(confirmation);
            requestAnimationFrame(() => heading.current?.focus());
          }}
        />
      )}
      <div role="status">
        {progress ? (
          <p className="muted">{progress}</p>
        ) : (
          notice && (
            <p className="notice info">
              {notice}{" "}
              {review.review_state === "confirmed" && (
                <a href="#version-history">View version history</a>
              )}
            </p>
          )
        )}
      </div>
      {review.next_attempt_at && (
        <p className="muted">
          Next attempt <DateLabel value={review.next_attempt_at} withTime />
        </p>
      )}
      {review.error_code && (
        <p className="notice error">
          {jobError(review.error_code)}{" "}
          {canRetry ? (
            "Retry analysis using the saved Word file."
          ) : (
            <>
              <a href="#new-template">Upload a new copy</a> to start another
              analysis.
            </>
          )}
        </p>
      )}
      <div className={review.mapping ? "document-review-layout" : undefined}>
        {review.mapping && (
          <DocumentView
            path={path}
            filename={review.filename}
            revision={review.revision}
            reload={() => void reload()}
            location={viewLocation}
            pending={
              activeChoice && {
                mode: "location",
                field_id: activeChoice.fieldId,
                choice_id: activeChoice.choiceId,
              }
            }
          />
        )}
        <div className="document-review-controls">
          {review.issues.length > 0 && (
            <div className="issues">
              <div className="title-row">
                <h4>Mapping issues</h4>
                <small role="status">
                  {[
                    blockers > 0 &&
                      `${blockers} ${blockers === 1 ? "blocker" : "blockers"}`,
                    warnings > 0 &&
                      `${warnings} ${warnings === 1 ? "warning" : "warnings"}`,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </small>
              </div>
              {orderedIssues.map((item, index) => {
                const field = item.field_id
                  ? locations.fields.get(item.field_id)
                  : undefined;
                const section =
                  field?.section ??
                  (item.group_id
                    ? locations.sections.get(item.group_id)
                    : undefined);
                const editorHere =
                  item.field_id && issueEditors.get(item.field_id) === index;
                return (
                  <div
                    className={`notice ${item.severity === "blocking" ? "error" : "warning"}`}
                    key={`${item.code}-${index}`}
                  >
                    <strong>
                      {item.severity === "blocking"
                        ? "Blocks confirmation"
                        : "Warning"}
                      {field && ` · ${field.field.label}`}
                    </strong>
                    {!!section?.length && (
                      <p className="word-context">{section.join(" › ")}</p>
                    )}
                    <p>
                      {item.code === "no_removable_block"
                        ? "If the CV has no value for this field, its label stays in Word and the value is blank. This warning alone does not block confirmation."
                        : item.message}
                    </p>
                    {field && review.mapping && (
                      <button
                        type="button"
                        className="show-word-location"
                        aria-label={`Show in document: ${field.field.label}`}
                        onClick={() =>
                          setViewLocation({
                            id: "field-" + field.field.field_id,
                            label: field.field.label,
                            reveal: true,
                          })
                        }
                      >
                        Show in document
                      </button>
                    )}
                    {item.location && (
                      <p className="word-context">{item.location}</p>
                    )}
                    {reviewable &&
                      item.code === "overlapping_targets" &&
                      editorHere && (
                        <p>
                          Keep the location for one field and choose a different
                          location for the other.
                        </p>
                      )}
                    {reviewable &&
                      item.severity === "blocking" &&
                      !field &&
                      !(item.field_id && issueEditors.has(item.field_id)) && (
                        <p>
                          If the mapping has no eligible location for this
                          issue, revise the affected section in Word and{" "}
                          <a href="#new-template">upload a new copy</a>.
                        </p>
                      )}
                    {item.field_id && editorHere && choiceEditor(item.field_id)}
                    {reviewable && field && item.severity === "blocking" && (
                      <div className="field-controls">
                        {editButton(field.field)}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {review.mapping && (
            <details open={reviewable} className="mapping">
              <summary>Word mapping</summary>
              <FieldOutline
                mapping={review.mapping}
                editable={reviewable}
                disabled={disabled}
                open={openField}
                move={moveField}
                correction={inlineEditor}
              />
              {review.mapping.protected_regions.length > 0 && (
                <>
                  <h4>Protected wording</h4>
                  <ul className="protected">
                    {review.mapping.protected_regions.map(
                      ({ kind, context }, index) => (
                        <li key={`${kind}-${index}`}>
                          <strong>
                            {kind === "comments" ? "Comments" : "Fixed text"}
                          </strong>
                          <span className="word-context">{context}</span>
                        </li>
                      )
                    )}
                  </ul>
                </>
              )}
            </details>
          )}
        </div>
      </div>
      {(review.review_state === "pending" || reviewable || needsReload) && (
        <div className="actions">
          {needsReload && (
            <button
              disabled={transaction.busy}
              onClick={() =>
                act("Reloading proposal…", "", async () => {
                  if (!(await reload())) throw new Error("Reload failed.");
                })
              }
            >
              Reload proposal
            </button>
          )}
          {canRetry && (
            <button
              className="primary"
              disabled={disabled}
              onClick={() =>
                act(
                  "Requesting analysis retry…",
                  "Analysis retry requested for this proposal.",
                  async () => {
                    updateProposal(
                      await mutate(path + "/retry-analysis", proposal, {
                        method: "POST",
                        body: { expected_revision: review.revision },
                      })
                    );
                  }
                )
              }
            >
              Retry analysis
            </button>
          )}
          {reviewable && (
            <>
              <button
                disabled={!!blockers || disabled}
                onClick={() =>
                  act(
                    "Preparing sample Word report…",
                    "Sample Word report download started.",
                    () =>
                      downloadWordPreview(path + "/preview", review.revision)
                  )
                }
              >
                <Icon name="download" /> Preview sample Word report
              </button>
              <button
                className="primary"
                disabled={!!blockers || disabled}
                onClick={() =>
                  act(
                    "Confirming template…",
                    "Template confirmed. Activate it in Version history to use it.",
                    async () => {
                      await mutate(path + "/confirm", version, {
                        method: "POST",
                        body: { expected_revision: review.revision },
                      });
                      await reload();
                    }
                  )
                }
              >
                Confirm template
              </button>
            </>
          )}
          {(review.review_state === "pending" || reviewable) && (
            <ConfirmAction
              label="Cancel proposal"
              cancelLabel="Keep proposal"
              pendingLabel="Canceling proposal…"
              description={`This discards the review and uploaded copy of ${review.filename}.`}
              disabled={disabled}
              onConfirm={async () => {
                await remove(path + "/cancel", "POST");
                await reload();
              }}
              afterConfirm={() => {
                heading.current?.focus();
                setNotice("Proposal canceled.");
              }}
            />
          )}
        </div>
      )}
    </article>
  );
}
