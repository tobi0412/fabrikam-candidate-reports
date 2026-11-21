"use client";

import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { message, mutate, PortalError } from "../../lib/api";
import {
  fieldEditorOptions,
  proposal,
  type FieldChange,
  type FieldEditorOptions,
  type FieldSource,
  type Proposal,
  type ReviewField,
} from "../../lib/contract";
import { ErrorMessage, Loading } from "../../lib/ui";
import { useSubmit } from "../../lib/use-submit";

export type FieldEdit = { kind: "add" } | { kind: "edit"; field: ReviewField };

const sources: { label: string; value: string; source: FieldSource }[] = [
  { label: "CV", value: "cv", source: { kind: "cv" } },
  {
    label: "Position job title",
    value: "job_title",
    source: { kind: "position", key: "job_title" },
  },
  {
    label: "Position hiring company",
    value: "hiring_company",
    source: { kind: "position", key: "hiring_company" },
  },
];

type EditorState =
  | { kind: "loading" }
  | { kind: "failed"; error: string; stale: boolean }
  | { kind: "ready"; revision: number; options: FieldEditorOptions };

function WordExcerpt({
  context,
  excerpt,
  heading = "Saved Word excerpt",
  empty = "Choose a Word location to see its excerpt.",
}: {
  context?: string | null;
  excerpt?: string | null;
  heading?: string;
  empty?: string;
}) {
  return (
    <figure className="field-excerpt" aria-live="polite">
      <figcaption>{heading}</figcaption>
      {context && <p className="word-context">{context}</p>}
      {excerpt?.trim() ? <blockquote>{excerpt}</blockquote> : <p>{empty}</p>}
    </figure>
  );
}

function FieldForm({
  edit,
  options,
  candidateName,
  initialContext,
  disabled,
  reloadDraft,
  save,
  close,
}: {
  edit: FieldEdit;
  options: FieldEditorOptions;
  candidateName: boolean;
  initialContext?: string | null;
  disabled: boolean;
  reloadDraft?: () => void;
  save: (change: FieldChange, notice: string) => void;
  close: () => void;
}) {
  const field = edit.kind === "edit" ? edit.field : null;
  const [groupId, setGroupId] = useState(
    field
      ? (options.current_group_id ?? "")
      : (options.sections.find((section) => section.choices.length)?.group_id ??
          "")
  );
  const [choiceId, setChoiceId] = useState(options.current_choice_id ?? "");
  const [label, setLabel] = useState(field?.label ?? "");
  const [description, setDescription] = useState(field?.description ?? "");
  const [sourceValue, setSourceValue] = useState(
    field?.source.kind === "position" ? field.source.key : "cv"
  );
  const [confirmRemove, setConfirmRemove] = useState(false);
  const removalHeading = useRef<HTMLHeadingElement>(null);
  const removeButton = useRef<HTMLButtonElement>(null);
  const section = options.sections.find(
    ({ group_id }) => (group_id ?? "") === groupId
  );
  const location = section?.choices.find(({ id }) => id === choiceId);
  const source = sources.find(({ value }) => value === sourceValue)?.source;
  const removal = options.removal;

  useEffect(() => {
    if (confirmRemove) removalHeading.current?.focus();
  }, [confirmRemove]);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (
      disabled ||
      !source ||
      !section ||
      !location ||
      !label.trim() ||
      !description.trim()
    )
      return;
    const details = {
      label: label.trim(),
      description: description.trim(),
      source,
      group_id: section.group_id,
      choice_id: location.id,
    };
    save(
      field
        ? { kind: "edit", field_id: field.field_id, ...details }
        : { kind: "add", ...details },
      `${details.label} saved at ${location.context}.`
    );
  }

  if (field && confirmRemove && removal) {
    return (
      <div className="field-removal">
        <h3 ref={removalHeading} tabIndex={-1}>
          Remove {field.label}?
        </h3>
        <WordExcerpt
          heading="What the report will show"
          context={removal.context}
          excerpt={removal.excerpt}
          empty={
            removal.excerpt === null
              ? "This field has no assigned location."
              : "This Word location will be blank."
          }
        />
        <p>
          The field will stop supplying a value. The saved Word formatting stays
          in place.
        </p>
        <div className="actions">
          {reloadDraft ? (
            <>
              <button type="button" onClick={close}>
                Cancel
              </button>
              <button type="button" onClick={reloadDraft}>
                Reload draft
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                disabled={disabled}
                onClick={() => {
                  setConfirmRemove(false);
                  requestAnimationFrame(() => removeButton.current?.focus());
                }}
              >
                Keep field
              </button>
              <button
                type="button"
                className="danger"
                disabled={disabled}
                onClick={() =>
                  save(
                    { kind: "remove", field_id: field.field_id },
                    `${field.label} removed.`
                  )
                }
              >
                Remove field
              </button>
            </>
          )}
        </div>
      </div>
    );
  }

  return (
    <form className="field-edit-form" onSubmit={submit}>
      <WordExcerpt
        context={location?.context ?? initialContext}
        excerpt={location?.excerpt}
        empty={
          location
            ? "The saved value area is blank."
            : "Choose a Word location to see its excerpt."
        }
      />
      <fieldset className="field-edit-inputs" disabled={disabled}>
        <label>
          Belongs to section
          <select
            value={groupId}
            onChange={(event) => {
              setGroupId(event.currentTarget.value);
              setChoiceId("");
            }}
          >
            {options.sections.map(({ group_id, path }) => (
              <option key={group_id ?? ""} value={group_id ?? ""}>
                {path.join(" › ")}
              </option>
            ))}
          </select>
        </label>
        <label>
          Word location
          <select
            disabled={!section?.choices.length}
            value={choiceId}
            onChange={(event) => setChoiceId(event.currentTarget.value)}
          >
            <option value="">Choose a location</option>
            {section?.choices.map(({ id, context }) => (
              <option key={id} value={id}>
                {context}
              </option>
            ))}
          </select>
        </label>
        {!section?.choices.length && (
          <p className="muted">
            No eligible Word locations in this section. Choose another section,
            or add a placeholder in Word and upload a new copy.
          </p>
        )}
        <label>
          Field name
          <input
            value={label}
            maxLength={2000}
            required
            onChange={(event) => setLabel(event.currentTarget.value)}
          />
        </label>
        <label>
          What to extract
          <textarea
            value={description}
            maxLength={2000}
            rows={3}
            required
            onChange={(event) => setDescription(event.currentTarget.value)}
          />
        </label>
        <label>
          Source
          <select
            value={sourceValue}
            disabled={candidateName}
            onChange={(event) => setSourceValue(event.currentTarget.value)}
          >
            {sources.map(({ label, value }) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </fieldset>
      {removal?.blocked_reason && (
        <p className="muted field-removal-reason">{removal.blocked_reason}</p>
      )}
      <div className="field-edit-actions">
        {removal && !removal.blocked_reason && !reloadDraft && (
          <button
            ref={removeButton}
            type="button"
            className="danger"
            disabled={disabled}
            onClick={() => setConfirmRemove(true)}
          >
            Remove field…
          </button>
        )}
        <button
          type="button"
          disabled={disabled && !reloadDraft}
          onClick={close}
        >
          Cancel
        </button>
        {reloadDraft ? (
          <button type="button" onClick={reloadDraft}>
            Reload draft
          </button>
        ) : (
          <button
            className="primary"
            disabled={
              disabled || !location || !label.trim() || !description.trim()
            }
          >
            {edit.kind === "edit" ? "Save field" : "Add field"}
          </button>
        )}
      </div>
    </form>
  );
}

export function FieldEditorDialog({
  edit,
  review,
  path,
  refresh,
  close,
  saved,
}: {
  edit: FieldEdit;
  review: Proposal;
  path: string;
  refresh: () => Promise<boolean>;
  close: () => void;
  saved: (updated: Proposal, notice: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const titleId = useId();
  const [state, setState] = useState<EditorState>({ kind: "loading" });
  const [error, setError] = useState("");
  const [reloadCount, setReloadCount] = useState(0);
  const [stale, setStale] = useState(false);
  const transaction = useSubmit();
  const fieldId = edit.kind === "edit" ? edit.field.field_id : undefined;
  const revision = review.revision;

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    heading.current?.focus();
    return () => element?.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void mutate(
      path + "/field-editor",
      fieldEditorOptions,
      {
        method: "POST",
        body: { expected_revision: revision, field_id: fieldId },
      },
      controller.signal
    )
      .then((options) => {
        if (!controller.signal.aborted)
          setState({ kind: "ready", revision, options });
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted)
          setState({
            kind: "failed",
            error: message(failure),
            stale:
              failure instanceof PortalError &&
              failure.code === "template_proposal_changed",
          });
      });
    return () => controller.abort();
  }, [fieldId, path, revision, reloadCount]);

  function retry() {
    void transaction.run(async () => {
      if (
        (stale || (state.kind === "failed" && state.stale)) &&
        !(await refresh())
      ) {
        setError("The draft could not be reloaded. Try again.");
        return;
      }
      setError("");
      setStale(false);
      setState({ kind: "loading" });
      setReloadCount((count) => count + 1);
    });
  }

  function save(change: FieldChange, notice: string) {
    if (state.kind !== "ready" || state.revision !== revision) return;
    void transaction.run(async () => {
      setError("");
      try {
        const updated = await mutate(path + "/fields", proposal, {
          method: "PATCH",
          body: { expected_revision: revision, change },
        });
        dialog.current?.close();
        saved(updated, notice);
      } catch (failure) {
        if (
          failure instanceof PortalError &&
          failure.code === "template_proposal_changed"
        ) {
          setStale(true);
          setError(
            "Another Manager saved this draft. Reload it before choosing a location."
          );
        } else {
          setError(message(failure));
        }
      }
    });
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby={titleId}
      className="field-dialog"
      onCancel={(event) => {
        if (transaction.busy) event.preventDefault();
        else close();
      }}
    >
      <h2 id={titleId} ref={heading} tabIndex={-1}>
        {edit.kind === "edit" ? `Edit ${edit.field.label}` : "Add field"}
      </h2>
      <ErrorMessage>
        {error || (state.kind === "failed" ? state.error : "")}
      </ErrorMessage>
      {(state.kind === "loading" ||
        (state.kind === "ready" && state.revision !== revision)) && (
        <Loading>Finding Word locations…</Loading>
      )}
      {state.kind === "ready" && state.revision === revision && (
        <FieldForm
          key={revision}
          edit={edit}
          options={state.options}
          disabled={transaction.busy || stale}
          reloadDraft={stale && !transaction.busy ? retry : undefined}
          candidateName={fieldId === review.mapping?.candidate_name_field_id}
          initialContext={
            edit.kind === "edit"
              ? (edit.field.target_context ??
                review.issues.find(
                  (issue) => issue.field_id === fieldId && issue.location
                )?.location)
              : null
          }
          save={save}
          close={close}
        />
      )}
      {(state.kind !== "ready" || state.revision !== revision) && (
        <div className="actions">
          <button type="button" disabled={transaction.busy} onClick={close}>
            Cancel
          </button>
          {(state.kind === "failed" || stale) && (
            <button type="button" disabled={transaction.busy} onClick={retry}>
              {stale || (state.kind === "failed" && state.stale)
                ? "Reload draft"
                : "Retry Word locations"}
            </button>
          )}
        </div>
      )}
    </dialog>
  );
}
