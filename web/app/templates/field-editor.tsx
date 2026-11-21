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

import { DocumentView, type DocumentLocation } from "./document-view";
import { editorSections, type FieldDestination } from "./field-sections";

export type FieldEdit =
  | { kind: "add"; destination: FieldDestination }
  | { kind: "edit" | "remove"; field: ReviewField }
  | { kind: "move"; field: ReviewField; destination?: FieldDestination };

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
  path,
  filename,
  revision,
  options,
  candidateName,
  initialContext,
  disabled,
  reloadDraft,
  refreshView,
  save,
  close,
}: {
  edit: FieldEdit;
  path: string;
  filename: string;
  revision: number;
  options: FieldEditorOptions;
  candidateName: boolean;
  initialContext?: string | null;
  disabled: boolean;
  reloadDraft?: () => void;
  refreshView: () => void;
  save: (change: FieldChange, notice: string) => void;
  close: () => void;
}) {
  const field = edit.kind === "add" ? null : edit.field;
  const destination = "destination" in edit ? edit.destination : undefined;
  const sections = editorSections(options, destination);
  const currentChoice = options.sections
    .find((item) => item.group_id === options.current_group_id)
    ?.choices.find(({ id }) => id === options.current_choice_id);
  const currentSection =
    options.current_group_id ?? currentChoice?.headings?.at(-1)?.id ?? "";
  const initialSection = destination?.id ?? currentSection;
  const initialChoices = sections.find(
    ({ id }) => id === initialSection
  )?.choices;
  const [sectionId, setSectionId] = useState(initialSection);
  const [choiceId, setChoiceId] = useState(
    edit.kind === "move" && initialSection !== currentSection
      ? initialChoices?.length === 1
        ? initialChoices[0].id
        : ""
      : (options.current_choice_id ?? "")
  );
  const [label, setLabel] = useState(field?.label ?? "");
  const [description, setDescription] = useState(field?.description ?? "");
  const initialSource =
    field?.source.kind === "position" ? field.source.key : "cv";
  const [sourceValue, setSourceValue] = useState(initialSource);
  const section = sections.find(({ id }) => id === sectionId);
  const location = section?.choices.find(({ id }) => id === choiceId);
  const source = sources.find(({ value }) => value === sourceValue)?.source;
  const removal = options.removal;
  const wordLocation =
    edit.kind === "remove" && removal?.paragraph_id
      ? { id: removal.paragraph_id, label: edit.field.label }
      : location?.paragraph_id
        ? { id: location.paragraph_id, label: location.context }
        : field && sectionId === currentSection
          ? { id: "field-" + field.field_id, label: field.label }
          : undefined;
  const change: FieldChange | undefined = (() => {
    if (edit.kind === "remove")
      return removal && !removal.blocked_reason
        ? { kind: "remove", field_id: edit.field.field_id }
        : undefined;
    if (!source || !section || !location) return;
    if (
      field &&
      label.trim() === field.label &&
      sourceValue === initialSource &&
      location.id === options.current_choice_id &&
      section.groupId === options.current_group_id
    )
      return;
    const details = {
      label: label.trim() || "New field",
      description: "Illustrative field",
      source,
      group_id: section.groupId,
      choice_id: location.id,
    };
    return field
      ? { kind: "edit", field_id: field.field_id, ...details }
      : { kind: "add", ...details };
  })();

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
      group_id: section.groupId,
      choice_id: location.id,
    };
    save(
      field
        ? { kind: "edit", field_id: field.field_id, ...details }
        : { kind: "add", ...details },
      edit.kind === "move"
        ? `${details.label} moved to ${section.label}.`
        : `${details.label} saved at ${location.context}.`
    );
  }

  if (edit.kind === "remove" && field) {
    if (!removal || removal.blocked_reason)
      return (
        <div className="field-removal">
          <p>{removal?.blocked_reason ?? "This field cannot be removed."}</p>
          <button type="button" onClick={close}>
            Close
          </button>
        </div>
      );
    return (
      <div className="field-removal field-removal-preview">
        <div className="editor-source">
          <DocumentView
            path={path}
            filename={filename}
            revision={revision}
            reload={refreshView}
            location={wordLocation}
            pending={change && { mode: "field", change }}
          />
        </div>
        <div>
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
            The field will stop supplying a value. The saved Word formatting
            stays in place.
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
                <button type="button" disabled={disabled} onClick={close}>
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
      </div>
    );
  }

  return (
    <form className="field-edit-form" onSubmit={submit}>
      <div className="editor-source">
        <DocumentView
          path={path}
          filename={filename}
          revision={revision}
          reload={refreshView}
          location={wordLocation}
          pending={change && { mode: "field", change }}
        />
        <WordExcerpt
          context={location?.context ?? initialContext}
          excerpt={location?.excerpt}
          empty={
            location
              ? "The saved value area is blank."
              : "Choose a Word location to see its excerpt."
          }
        />
      </div>
      <fieldset className="field-edit-inputs" disabled={disabled}>
        <label>
          Belongs to section
          <select
            value={sectionId}
            onChange={(event) => {
              const selected = event.currentTarget.value;
              setSectionId(selected);
              const next = sections.find(({ id }) => id === selected);
              setChoiceId(
                edit.kind === "move" && next?.choices.length === 1
                  ? next.choices[0].id
                  : ""
              );
            }}
          >
            {sections.map(({ id, label }) => (
              <option key={id} value={id}>
                {label}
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
        {edit.kind !== "move" && (
          <>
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
          </>
        )}
      </fieldset>
      {removal?.blocked_reason && (
        <p className="muted field-removal-reason">{removal.blocked_reason}</p>
      )}
      <div className="field-edit-actions">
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
            {edit.kind === "move"
              ? "Move field"
              : edit.kind === "edit"
                ? "Save field"
                : "Add field"}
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
  saved: (
    updated: Proposal,
    notice: string,
    location?: DocumentLocation
  ) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const titleId = useId();
  const [state, setState] = useState<EditorState>({ kind: "loading" });
  const [error, setError] = useState("");
  const [reloadCount, setReloadCount] = useState(0);
  const [stale, setStale] = useState(false);
  const transaction = useSubmit();
  const fieldId = edit.kind !== "add" ? edit.field.field_id : undefined;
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
        const location =
          change.kind === "remove"
            ? state.options.removal
            : state.options.sections
                .find((section) => section.group_id === change.group_id)
                ?.choices.find((choice) => choice.id === change.choice_id);
        dialog.current?.close();
        saved(
          updated,
          notice,
          location?.paragraph_id
            ? {
                id: location.paragraph_id,
                label: location.context ?? "Updated Word location",
              }
            : undefined
        );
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
        {edit.kind === "remove"
          ? `Remove ${edit.field.label}?`
          : edit.kind === "move"
            ? `Move ${edit.field.label}`
            : edit.kind === "edit"
              ? `Edit ${edit.field.label}`
              : "Add field"}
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
          path={path}
          filename={review.filename}
          revision={revision}
          options={state.options}
          disabled={transaction.busy || stale}
          reloadDraft={stale && !transaction.busy ? retry : undefined}
          refreshView={() => {
            void transaction.run(async () => {
              if (await refresh()) setError("");
              else setError("The draft could not be reloaded. Try again.");
            });
          }}
          candidateName={fieldId === review.mapping?.candidate_name_field_id}
          initialContext={
            edit.kind !== "add"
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
