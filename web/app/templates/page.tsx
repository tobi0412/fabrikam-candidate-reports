"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  fileForm,
  message,
  mutate,
  PortalError,
  read,
  remove,
} from "../../lib/api";
import {
  proposal,
  templateList,
  version,
  type Proposal,
  type ReviewField,
  type ReviewGroup,
  type TemplateList,
} from "../../lib/contract";
import {
  ErrorMessage,
  isPending,
  jobError,
  PortalShell,
  readableDate,
  Status,
  usePolling,
} from "../../lib/ui";
import { useSubmit } from "../../lib/use-submit";

function Fields({ fields }: { fields: ReviewField[] }) {
  if (!fields.length) return null;
  return (
    <dl className="review-fields">
      {fields.map((field) => (
        <div key={field.field_id}>
          <dt>
            {field.label}
            <small>
              {field.source.kind === "cv"
                ? "CV"
                : field.source.key === "job_title"
                  ? "Position job title"
                  : "Position hiring company"}
            </small>
          </dt>
          <dd>{field.description}</dd>
          {field.target_context && (
            <dd className="word-context">{field.target_context}</dd>
          )}
        </div>
      ))}
    </dl>
  );
}

function Groups({ groups }: { groups: ReviewGroup[] }) {
  return groups.map((group) => (
    <details className="review-group" key={group.group_id} open>
      <summary>{group.context}</summary>
      <Fields fields={group.fields} />
      <Groups groups={group.groups} />
    </details>
  ));
}

function ProposalReview({
  review,
  refresh,
}: {
  review: Proposal;
  refresh: () => Promise<void>;
}) {
  const transaction = useSubmit();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const path = `/templates/${review.proposal_id}`;
  const reviewable = review.review_state === "reviewable";
  const hasBlockers = review.issues.some(
    (item) => item.severity === "blocking"
  );

  function act(operation: () => Promise<unknown>) {
    void transaction.run(async () => {
      setError("");
      setNotice("");
      try {
        await operation();
        await refresh();
      } catch (failure) {
        if (
          failure instanceof PortalError &&
          failure.code === "template_proposal_changed"
        ) {
          setNotice(
            "Another Manager saved this review. Review the current choices before trying again."
          );
          await refresh();
        } else setError(message(failure));
      }
    });
  }

  return (
    <article className="surface proposal">
      <div className="title-row">
        <h3>{review.filename}</h3>
        {review.review_state === "pending" && review.analysis_state ? (
          <Status state={review.analysis_state} />
        ) : (
          <span className="status">
            {review.review_state === "reviewable"
              ? "Ready for review"
              : review.review_state === "confirmed"
                ? "Confirmed"
                : "Canceled"}
          </span>
        )}
      </div>
      {review.next_attempt_at && (
        <p className="muted">
          Next attempt {readableDate(review.next_attempt_at)}
        </p>
      )}
      {review.error_code && (
        <p className="notice error">{jobError(review.error_code)}</p>
      )}
      {review.mapping && (
        <details open={reviewable} className="mapping">
          <summary>Word mapping</summary>
          <Fields fields={review.mapping.fields} />
          {review.mapping.groups.length > 0 && (
            <>
              <h4>Repeated sections</h4>
              <Groups groups={review.mapping.groups} />
            </>
          )}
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
      {review.issues.length > 0 && (
        <div className="issues">
          <h4>Mapping issues</h4>
          {review.issues.map((item, index) => (
            <div
              className={`notice ${item.severity === "blocking" ? "error" : "warning"}`}
              key={`${item.code}-${index}`}
            >
              <strong>
                {item.severity === "blocking"
                  ? "Blocks confirmation"
                  : "Warning"}
              </strong>
              <p>{item.message}</p>
              {item.location && <p>{item.location}</p>}
              {reviewable && item.field_id && item.choices.length > 0 && (
                <ul className="choices">
                  {item.choices.map((choice) => (
                    <li key={choice.id}>
                      <span className="word-context">{choice.context}</span>
                      <button
                        disabled={transaction.busy}
                        onClick={() =>
                          act(() =>
                            mutate(path + "/mapping", proposal, {
                              method: "PATCH",
                              body: {
                                expected_revision: review.revision,
                                field_id: item.field_id,
                                choice_id: choice.id,
                              },
                            })
                          )
                        }
                      >
                        Use this location
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </div>
      )}
      <ErrorMessage>{error}</ErrorMessage>
      {notice && (
        <p className="notice warning" role="status">
          {notice}
        </p>
      )}
      {(review.review_state === "pending" || reviewable) && (
        <div className="actions">
          {reviewable && (
            <button
              className="primary"
              disabled={hasBlockers || transaction.busy}
              onClick={() =>
                act(() =>
                  mutate(path + "/confirm", version, {
                    method: "POST",
                    body: { expected_revision: review.revision },
                  })
                )
              }
            >
              Confirm template
            </button>
          )}
          <button
            disabled={transaction.busy}
            onClick={() => {
              if (window.confirm("Cancel this template proposal?"))
                act(() => remove(path + "/cancel", "POST"));
            }}
          >
            Cancel proposal
          </button>
        </div>
      )}
    </article>
  );
}

function Templates() {
  const [library, setLibrary] = useState<TemplateList>();
  const [file, setFile] = useState<File>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const sequence = useRef(0);
  const transaction = useSubmit();

  async function refresh(signal?: AbortSignal) {
    const request = ++sequence.current;
    try {
      const current = await read("/templates", templateList, signal);
      if (request === sequence.current && !signal?.aborted) setLibrary(current);
    } catch (failure) {
      if (request === sequence.current && !signal?.aborted)
        setError(message(failure));
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    read("/templates", templateList, controller.signal)
      .then(setLibrary)
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setError(message(failure));
      });
    return () => controller.abort();
  }, []);

  usePolling(
    library?.proposals.some((review) => isPending(review.analysis_state)) ??
      false,
    refresh
  );

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file) return;
    const form = event.currentTarget;
    void transaction.run(async () => {
      setError("");
      setNotice("");
      try {
        await mutate("/templates", proposal, {
          method: "POST",
          body: fileForm(file),
          key: transaction.key("template"),
        });
        transaction.reset("template");
        form.reset();
        setFile(undefined);
        setNotice("Template analysis queued.");
        await refresh();
      } catch (failure) {
        setError(message(failure));
      }
    });
  }

  return (
    <>
      <header className="page-heading">
        <div>
          <h1>Templates</h1>
          <p className="muted">
            Review Word templates and choose the active version for new reports
            across all Positions.
          </p>
        </div>
      </header>
      <ErrorMessage>{error}</ErrorMessage>
      <div className="position-tools">
        <section className="surface">
          <h2>Upload a template</h2>
          <p className="muted">DOCX · 15 MiB per file</p>
          <form onSubmit={upload} className="form-stack">
            <label className="file-zone">
              Choose a Word template
              <input
                type="file"
                accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                disabled={transaction.busy}
                onChange={(event) => {
                  transaction.reset("template");
                  setFile(event.currentTarget.files?.[0]);
                }}
              />
            </label>
            {notice && (
              <p className="notice success" role="status">
                {notice}
              </p>
            )}
            <div>
              <button
                className="primary"
                disabled={!file || transaction.busy || !library}
              >
                Upload template
              </button>
            </div>
          </form>
        </section>
        <section className="surface">
          <h2>Version history</h2>
          {library?.versions.length ? (
            <ul className="versions">
              {library.versions.map((item) => (
                <li key={item.template_version_id}>
                  <div>
                    <strong>{item.filename}</strong>
                    <small>{readableDate(item.confirmed_at)}</small>
                  </div>
                  {item.is_active ? (
                    <span className="status succeeded">Active</span>
                  ) : (
                    <button
                      disabled={transaction.busy}
                      onClick={() =>
                        void transaction.run(async () => {
                          setError("");
                          try {
                            await mutate(
                              `/templates/${item.template_version_id}/activate`,
                              version,
                              { method: "POST" }
                            );
                            await refresh();
                          } catch (failure) {
                            setError(message(failure));
                          }
                        })
                      }
                    >
                      Activate
                    </button>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">
              {library ? "No confirmed versions." : "Loading versions…"}
            </p>
          )}
        </section>
      </div>
      <section className="candidate-list">
        <h2>Template proposals</h2>
        {library?.proposals.length ? (
          library.proposals.map((review) => (
            <ProposalReview
              key={review.proposal_id}
              review={review}
              refresh={refresh}
            />
          ))
        ) : (
          <p className="surface empty">
            {library ? "No template proposals." : "Loading proposals…"}
          </p>
        )}
      </section>
    </>
  );
}

export default function TemplatesPage() {
  return (
    <PortalShell section="templates">
      {(account) =>
        account.role === "Manager" ? (
          <Templates />
        ) : (
          <section className="surface">
            <h1>Templates</h1>
            <p className="muted">
              A Manager account is required to manage templates.
            </p>
            <Link href="/">Return to Positions</Link>
          </section>
        )
      }
    </PortalShell>
  );
}
