"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { fileForm, message, mutate, read } from "../../lib/api";
import {
  proposal,
  templateList,
  version,
  type Proposal,
  type TemplateList,
} from "../../lib/contract";
import {
  DateLabel,
  ErrorMessage,
  Icon,
  Loading,
  isPending,
  PortalShell,
  usePolling,
  Workflow,
} from "../../lib/ui";
import { useSubmit } from "../../lib/use-submit";
import { ProposalReview } from "./proposal-review";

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
      return true;
    } catch (failure) {
      if (request === sequence.current && !signal?.aborted)
        setError(message(failure));
      return false;
    }
  }

  function updateProposal(updated: Proposal) {
    setLibrary(
      (current) =>
        current && {
          ...current,
          proposals: current.proposals.map((existing) =>
            existing.proposal_id === updated.proposal_id &&
            existing.revision <= updated.revision
              ? updated
              : existing
          ),
        }
    );
    void refresh();
  }

  function proposalDeleted(id: string) {
    setLibrary(
      (current) =>
        current && {
          ...current,
          proposals: current.proposals.filter(
            (item) => item.proposal_id !== id
          ),
        }
    );
    document.getElementById("proposals-title")?.focus();
    setNotice("Proposal deleted.");
    void refresh();
  }

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, []);

  usePolling(
    library?.proposals.some((review) => isPending(review.analysis_state)) ??
      false,
    async (signal) => {
      await refresh(signal);
    }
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
            description: "Resolve issues, preview, and confirm",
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
                  updateProposal={updateProposal}
                  proposalDeleted={proposalDeleted}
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
                    <div className="version-actions">
                      {item.is_active && (
                        <span className="status succeeded">Active</span>
                      )}
                      <button
                        type="button"
                        disabled={transaction.busy}
                        aria-describedby={`version-${item.template_version_id}`}
                        onClick={() =>
                          void transaction.run(async () => {
                            setError("");
                            setNotice("");
                            try {
                              await mutate(
                                `/templates/${item.template_version_id}/draft`,
                                proposal,
                                { method: "POST" }
                              );
                              await refresh();
                              document
                                .getElementById("proposals-title")
                                ?.focus();
                              setNotice(
                                "Draft created from the saved Word template."
                              );
                            } catch (failure) {
                              setError(message(failure));
                            }
                          })
                        }
                      >
                        Create draft
                      </button>
                      {!item.is_active && (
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
                    </div>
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
