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
  ConfirmAction,
  DateLabel,
  ErrorMessage,
  Icon,
  Loading,
  isPending,
  jobError,
  PortalShell,
  Status,
  usePolling,
  Workflow,
} from "../../lib/ui";
import { useSubmit } from "../../lib/use-submit";

function Fields({ fields }: { fields: ReviewField[] }) {
  if (!fields.length) return null;
  return (
    <dl className="review-fields">
      {fields.map((field) => (
        <div key={field.field_id}>
          <dt>{field.label}</dt>
          {field.source.kind === "position" && (
            <dd className="source-key">
              From{" "}
              {field.source.key === "job_title"
                ? "Position job title"
                : "Position hiring company"}
            </dd>
          )}
          <dd>{field.description}</dd>
          {field.target_context && (
            <dd className="word-context">{field.target_context}</dd>
          )}
        </div>
      ))}
    </dl>
  );
}

function FieldSources({ fields }: { fields: ReviewField[] }) {
  if (!fields.length) return null;
  const cv = fields.filter(({ source }) => source.kind === "cv");
  const position = fields.filter(({ source }) => source.kind === "position");
  return (
    <div className="field-sources">
      {!!cv.length && (
        <div>
          <h5>From the CV</h5>
          <Fields fields={cv} />
        </div>
      )}
      {!!position.length && (
        <div>
          <h5>From the Position</h5>
          <Fields fields={position} />
        </div>
      )}
    </div>
  );
}

function Groups({ groups }: { groups: ReviewGroup[] }) {
  return groups.map((group) => (
    <details className="review-group" key={group.group_id}>
      <summary>{group.context}</summary>
      <FieldSources fields={group.fields} />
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
  const blockers = review.issues.filter(
    (item) => item.severity === "blocking"
  ).length;
  const warnings = review.issues.length - blockers;
  const orderedIssues = [...review.issues].sort(
    (a, b) =>
      Number(b.severity === "blocking") - Number(a.severity === "blocking")
  );
  const heading = useRef<HTMLHeadingElement>(null);

  function act(operation: () => Promise<unknown>, success: string) {
    void transaction.run(async () => {
      setError("");
      setNotice("");
      try {
        heading.current?.focus();
        await operation();
        await refresh();
        setNotice(success);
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
      <div className="title-row proposal-heading">
        <h3 tabIndex={-1} ref={heading}>
          {review.filename}
        </h3>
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
      </div>
      {review.next_attempt_at && (
        <p className="muted">
          Next attempt <DateLabel value={review.next_attempt_at} withTime />
        </p>
      )}
      {review.error_code && (
        <p className="notice error" role="status">
          {jobError(review.error_code)} Upload a new copy to try again.
        </p>
      )}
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
          {orderedIssues.map((item, index) => (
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
              {item.location && <p className="word-context">{item.location}</p>}
              {reviewable &&
                item.severity === "blocking" &&
                !item.choices.length && (
                  <p>
                    Revise the affected section in Word and upload a new
                    proposal.
                  </p>
                )}
              {reviewable && item.field_id && item.choices.length > 0 && (
                <ul className="choices">
                  {item.choices.map((choice) => (
                    <li key={choice.id}>
                      <span
                        className="word-context"
                        id={`${review.proposal_id}-${index}-${choice.id}`}
                      >
                        {choice.context}
                      </span>
                      <button
                        aria-describedby={`${review.proposal_id}-${index}-${choice.id}`}
                        disabled={transaction.busy}
                        onClick={() =>
                          act(
                            () =>
                              mutate(path + "/mapping", proposal, {
                                method: "PATCH",
                                body: {
                                  expected_revision: review.revision,
                                  field_id: item.field_id,
                                  choice_id: choice.id,
                                },
                              }),
                            "Mapping choice saved."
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
      {review.mapping && (
        <details open={reviewable} className="mapping">
          <summary>Word mapping</summary>
          <FieldSources fields={review.mapping.fields} />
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
      <ErrorMessage>{error}</ErrorMessage>
      <div role="status">
        {transaction.busy ? (
          <p className="muted">Saving review…</p>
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
      {(review.review_state === "pending" || reviewable) && (
        <div className="actions">
          {reviewable && (
            <button
              className="primary"
              disabled={!!blockers || transaction.busy}
              onClick={() =>
                act(
                  () =>
                    mutate(path + "/confirm", version, {
                      method: "POST",
                      body: { expected_revision: review.revision },
                    }),
                  "Template confirmed. Activate it in Version history to use it."
                )
              }
            >
              Confirm template
            </button>
          )}
          <ConfirmAction
            label="Cancel proposal"
            cancelLabel="Keep proposal"
            pendingLabel="Canceling proposal…"
            description={`This discards the review and uploaded copy of ${review.filename}.`}
            disabled={transaction.busy}
            onConfirm={async () => {
              await remove(path + "/cancel", "POST");
              await refresh();
            }}
            afterConfirm={() => {
              heading.current?.focus();
              setNotice("Proposal canceled.");
            }}
          />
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
      if (request === sequence.current && !signal?.aborted) {
        setLibrary(current);
        setError("");
      }
    } catch (failure) {
      if (request === sequence.current && !signal?.aborted)
        setError(message(failure));
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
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

  const active = library?.versions.find((item) => item.is_active);
  const versionHeading = useRef<HTMLHeadingElement>(null);

  return (
    <>
      <header className="page-heading">
        <div>
          <h1>Templates</h1>
          <p className="muted">
            Review Word mappings and choose the template used for new reports.
          </p>
        </div>
      </header>
      <Workflow
        label="Template workflow"
        steps={[
          {
            label: "Upload template",
            description: "Start with a Word document",
            href: "#new-template",
          },
          {
            label: "Review mapping",
            description: "Resolve issues and confirm",
            href: "#proposals-title",
          },
          {
            label: "Activate version",
            description: "Use it for newly queued reports",
            href: "#version-history",
          },
        ]}
      />
      {library && (
        <div className="active-template">
          <Icon name="templates" className="document-icon" />
          <div>
            <h2>Active template</h2>
            <p className="muted">
              {active
                ? active.filename
                : "Activate a confirmed version to enable report generation."}
            </p>
          </div>
          {active && <a href="#version-history">View versions</a>}
        </div>
      )}
      <ErrorMessage>{error}</ErrorMessage>
      <div className="template-updates" role="status">
        {transaction.busy ? (
          <p className="muted">Saving template changes…</p>
        ) : (
          notice && <p className="notice success">{notice}</p>
        )}
      </div>
      {!library &&
        (error ? (
          <button onClick={() => void refresh()}>Reload Templates</button>
        ) : (
          <Loading>Loading Templates…</Loading>
        ))}
      <div className="template-workspace">
        <section
          className="surface template-upload"
          aria-labelledby="new-template"
        >
          <div className="panel-heading">
            <h2 id="new-template" tabIndex={-1}>
              Upload template
            </h2>
            <p className="muted">DOCX, up to 15 MiB</p>
          </div>
          <form onSubmit={upload} className="form-stack">
            <div className="file-selection">
              <label className="file-button">
                Choose Word file
                <input
                  type="file"
                  name="file"
                  accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  disabled={transaction.busy}
                  onChange={(event) => {
                    transaction.reset("template");
                    setFile(event.currentTarget.files?.[0]);
                  }}
                />
              </label>
              {file && <small>{file.name}</small>}
            </div>
            <div>
              <button
                className="primary"
                disabled={!file || transaction.busy || !library}
              >
                <Icon name="upload" /> Upload for review
              </button>
            </div>
          </form>
        </section>
        <section className="proposal-list" aria-labelledby="proposals-title">
          <h2 id="proposals-title" tabIndex={-1}>
            Template proposals
          </h2>
          {library &&
            (library.proposals.length ? (
              library.proposals.map((review) => (
                <ProposalReview
                  key={review.proposal_id}
                  review={review}
                  refresh={refresh}
                />
              ))
            ) : (
              <p className="surface empty">
                Upload a Word template to review its field mapping.
              </p>
            ))}
        </section>
        <section className="surface history" aria-labelledby="version-history">
          <div className="panel-heading">
            <h2 id="version-history" tabIndex={-1} ref={versionHeading}>
              Version history
            </h2>
            <p className="muted">
              Activation applies to newly queued reports across all positions.
            </p>
          </div>
          {library?.versions.length ? (
            <ul className="versions">
              {library.versions.map((item) => {
                const rollback =
                  active &&
                  Date.parse(item.confirmed_at) <
                    Date.parse(active.confirmed_at);
                return (
                  <li key={item.template_version_id}>
                    <div>
                      <strong id={`version-${item.template_version_id}`}>
                        {item.filename}
                      </strong>
                      <small>
                        Confirmed <DateLabel value={item.confirmed_at} />
                      </small>
                    </div>
                    {item.is_active ? (
                      <span className="status succeeded">Active</span>
                    ) : (
                      <button
                        disabled={transaction.busy}
                        aria-describedby={`version-${item.template_version_id}`}
                        onClick={() =>
                          void transaction.run(async () => {
                            setError("");
                            setNotice("");
                            versionHeading.current?.focus();
                            try {
                              await mutate(
                                `/templates/${item.template_version_id}/activate`,
                                version,
                                { method: "POST" }
                              );
                              await refresh();
                              setNotice(
                                rollback
                                  ? "Earlier template restored."
                                  : "Template activated."
                              );
                            } catch (failure) {
                              setError(message(failure));
                            }
                          })
                        }
                      >
                        {rollback ? "Roll back" : "Activate"}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            library && (
              <p className="muted">
                Confirm a reviewed proposal to add the first version.
              </p>
            )
          )}
        </section>
      </div>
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
            <Link href="/">Return to positions</Link>
          </section>
        )
      }
    </PortalShell>
  );
}
