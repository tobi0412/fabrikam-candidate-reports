"use client";

import { useState, type FormEvent } from "react";
import { fileForm, message, mutate } from "../../../lib/api";
import {
  proposal,
  type Proposal,
  type TemplateVersion,
} from "../../../lib/contract";
import { useToast } from "../../../lib/toast";
import { ErrorMessage, Icon } from "../../../lib/ui";
import { useSubmit } from "../../../lib/use-submit";
import { ProposalReview } from "../proposal-review";
import { useTemplates } from "../workspace";

const versionDate = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

export default function TemplateDraftsPage() {
  const { library, refresh, setLibrary } = useTemplates();
  const [file, setFile] = useState<File>();
  const [versionId, setVersionId] = useState("");
  const [error, setError] = useState("");
  const transaction = useSubmit();
  const showToast = useToast();
  const drafts = library.proposals.filter(
    (item) => item.review_state !== "confirmed"
  );

  function saveDraft(
    operation: () => Promise<Proposal>,
    success: string,
    reset: () => void
  ) {
    void transaction.run(async () => {
      setError("");
      try {
        const draft = await operation();
        reset();
        setLibrary((current) => ({
          ...current,
          proposals: [
            draft,
            ...current.proposals.filter(
              (item) => item.proposal_id !== draft.proposal_id
            ),
          ],
        }));
        showToast(success);
        await refresh();
        document.getElementById("drafts-title")?.focus();
      } catch (failure) {
        setError(message(failure));
      }
    });
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file) return;
    const form = event.currentTarget;
    saveDraft(
      () =>
        mutate("/templates", proposal, {
          method: "POST",
          body: fileForm(file),
          key: transaction.key("template"),
        }),
      "Template analysis queued.",
      () => {
        transaction.reset("template");
        form.reset();
        setFile(undefined);
      }
    );
  }

  function copyVersion(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!versionId) return;
    saveDraft(
      () =>
        mutate(`/templates/${encodeURIComponent(versionId)}/draft`, proposal, {
          method: "POST",
        }),
      "Draft created from the saved Word template.",
      () => setVersionId("")
    );
  }

  function updateProposal(updated: Proposal) {
    setLibrary((current) => ({
      ...current,
      proposals: current.proposals.map((existing) =>
        existing.proposal_id === updated.proposal_id &&
        existing.revision <= updated.revision
          ? updated
          : existing
      ),
    }));
    void refresh();
  }

  function proposalConfirmed(confirmed: TemplateVersion) {
    setLibrary((current) => ({
      ...current,
      versions: current.versions.some(
        ({ template_version_id }) =>
          template_version_id === confirmed.template_version_id
      )
        ? current.versions
        : [confirmed, ...current.versions],
      proposals: current.proposals.map((item) =>
        item.proposal_id === confirmed.proposal_id
          ? {
              ...item,
              review_state: "confirmed",
              confirmed_version_id: confirmed.template_version_id,
            }
          : item
      ),
    }));
    document.getElementById("drafts-title")?.focus();
    void refresh();
  }

  function proposalDeleted(id: string) {
    setLibrary((current) => ({
      ...current,
      proposals: current.proposals.filter((item) => item.proposal_id !== id),
    }));
    document.getElementById("drafts-title")?.focus();
    showToast("Proposal deleted.");
    void refresh();
  }

  return (
    <div className="drafts-page">
      <ErrorMessage>{error}</ErrorMessage>
      {transaction.busy && <p role="status">Saving draft…</p>}
      <div className="draft-start">
        <section className="surface" aria-labelledby="new-template">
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
              <button className="primary" disabled={!file || transaction.busy}>
                <Icon name="upload" /> Upload for review
              </button>
            </div>
          </form>
        </section>
        {library.versions.length > 0 && (
          <section className="surface" aria-labelledby="copy-template-title">
            <div className="panel-heading">
              <h2 id="copy-template-title">Start from a confirmed version</h2>
              <p className="muted">
                Reuse a saved Word template and review its mapping.
              </p>
            </div>
            <form onSubmit={copyVersion} className="form-stack">
              <select
                aria-label="Confirmed version"
                value={versionId}
                disabled={transaction.busy}
                onChange={(event) => setVersionId(event.currentTarget.value)}
              >
                <option value="">Choose a version</option>
                {library.versions.map((item) => (
                  <option
                    key={item.template_version_id}
                    value={item.template_version_id}
                  >
                    {item.filename} (
                    {versionDate.format(new Date(item.confirmed_at))})
                    {item.is_active ? " — Active" : ""}
                  </option>
                ))}
              </select>
              <div>
                <button disabled={!versionId || transaction.busy}>
                  Create draft
                </button>
              </div>
            </form>
          </section>
        )}
      </div>
      <section className="proposal-list" aria-labelledby="drafts-title">
        <h2 id="drafts-title" tabIndex={-1}>
          Template drafts
        </h2>
        {drafts.length ? (
          drafts.map((review) => (
            <ProposalReview
              key={review.proposal_id}
              review={review}
              refresh={refresh}
              draftActions={{
                updateProposal,
                proposalConfirmed,
                proposalDeleted,
              }}
            />
          ))
        ) : (
          <p className="surface empty">No drafts to review.</p>
        )}
      </section>
    </div>
  );
}
