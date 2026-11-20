"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  endpoint,
  fileForm,
  message,
  mutate,
  PortalError,
  read,
  remove,
} from "../../../lib/api";
import {
  batchResult,
  generation,
  positionDetail,
  revision,
  type Candidate,
  type FileIssue,
  type Position,
} from "../../../lib/contract";
import {
  ErrorMessage,
  isPending,
  jobError,
  PortalShell,
  readableDate,
  Status,
  usePolling,
} from "../../../lib/ui";
import { useSubmit } from "../../../lib/use-submit";

const coverLetter =
  "Document appears to be a cover letter — partial data extracted; upload full CV to replace.";
type Refresh = () => Promise<void>;

function KeepFields({
  position,
  onSave,
  onConflict,
}: {
  position: Position;
  onSave: (value: Position) => void;
  onConflict: Refresh;
}) {
  const [fields, setFields] = useState(
    () => new Set(position.keep_label_field_ids)
  );
  const [error, setError] = useState("");
  const submission = useSubmit();

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void submission.run(async () => {
      setError("");
      try {
        onSave(
          await mutate(
            `/positions/${position.position_id}/missing-fields`,
            positionDetail,
            {
              method: "PATCH",
              body: {
                expected_template_version_id:
                  position.effective_template_version_id,
                keep_label_field_ids: Array.from(fields),
              },
            }
          )
        );
      } catch (failure) {
        setError(message(failure));
        if (
          failure instanceof PortalError &&
          failure.code === "template_version_changed"
        ) {
          await onConflict();
        }
      }
    });
  }

  const noFields = position.available_keep_label_fields.length === 0;
  const dirty =
    fields.size !== position.keep_label_field_ids.length ||
    position.keep_label_field_ids.some((id) => !fields.has(id));
  return (
    <section className="surface">
      <h2>Keep label if missing</h2>
      {noFields ? (
        <p className="muted">
          {position.effective_template_version_id
            ? "This template has no optional labels."
            : "A Manager must activate a template before you can upload CVs."}
        </p>
      ) : (
        <form onSubmit={save} className="form-stack">
          <p className="muted">
            Checked labels stay in Word with a blank value for follow-up.
          </p>
          <fieldset className="checklist" disabled={submission.busy}>
            <legend className="sr-only">Fields to keep</legend>
            {position.available_keep_label_fields.map((item) => (
              <label key={item.field_id} className="check-option">
                <input
                  type="checkbox"
                  checked={fields.has(item.field_id)}
                  onChange={(event) => {
                    const checked = event.currentTarget.checked;
                    setFields((current) => {
                      const updated = new Set(current);
                      if (checked) updated.add(item.field_id);
                      else updated.delete(item.field_id);
                      return updated;
                    });
                  }}
                />
                <span>
                  {item.label}
                  {item.group_path.length > 0 && (
                    <small>{item.group_path.join(" / ")}</small>
                  )}
                </span>
              </label>
            ))}
          </fieldset>
          <ErrorMessage>{error}</ErrorMessage>
          <div>
            <button disabled={!dirty || submission.busy}>Save checklist</button>
          </div>
        </form>
      )}
    </section>
  );
}

type PdfDraft = { id: number; file: File; issue?: FileIssue["code"] };

function BatchUpload({
  position,
  refresh,
  onConflict,
}: {
  position: Position;
  refresh: Refresh;
  onConflict: Refresh;
}) {
  const [files, setFiles] = useState<PdfDraft[]>([]);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const sequence = useRef(0);
  const submission = useSubmit();

  function changeFiles(added: FileList | null) {
    if (!added?.length) return;
    const incoming = Array.from(added, (file) => ({
      id: ++sequence.current,
      file,
    }));
    submission.reset("batch");
    setFiles((current) => [...current, ...incoming]);
    setError("");
  }

  function applyIssues(issues: FileIssue[]) {
    setFiles(
      issues.flatMap(({ file_index, code }) => {
        const original = files[file_index];
        return original ? [{ ...original, issue: code }] : [];
      })
    );
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!files.length || !position.effective_template_version_id) return;
    const data = new FormData();
    data.append(
      "expected_template_version_id",
      position.effective_template_version_id
    );
    for (const { file } of files) data.append("files", file);
    void submission.run(async () => {
      setError("");
      setResult("");
      try {
        const saved = await mutate(
          `/positions/${position.position_id}/candidates`,
          batchResult,
          {
            method: "POST",
            body: data,
            key: submission.key("batch"),
          }
        );
        submission.reset("batch");
        applyIssues(saved.issues);
        setResult(
          saved.accepted.length === 1
            ? "1 report queued."
            : `${saved.accepted.length} reports queued.`
        );
        await refresh();
      } catch (failure) {
        setError(message(failure));
        if (!(failure instanceof PortalError)) return;
        if (failure.code === "invalid_batch") applyIssues(failure.issues);
        if (failure.code === "template_version_changed") {
          submission.reset("batch");
          await onConflict();
        }
      }
    });
  }

  return (
    <section className="surface">
      <h2>Upload CVs</h2>
      <p className="muted">PDF · 15 MiB per file</p>
      <form onSubmit={upload} className="form-stack">
        <label className="file-zone">
          Add PDF files
          <input
            type="file"
            accept="application/pdf,.pdf"
            multiple
            disabled={submission.busy}
            onChange={(event) => {
              changeFiles(event.currentTarget.files);
              event.currentTarget.value = "";
            }}
          />
        </label>
        {files.length > 0 && (
          <ul className="draft-files">
            {files.map((item) => (
              <li key={item.id}>
                <div>
                  <strong>{item.file.name}</strong>
                  {item.issue && (
                    <span className="file-issue">
                      {item.issue === "file_too_large"
                        ? "Exceeds 15 MiB."
                        : "This PDF could not be read."}
                    </span>
                  )}
                </div>
                <div className="actions">
                  {item.issue && (
                    <label className="file-button">
                      Replace<span className="sr-only"> {item.file.name}</span>
                      <input
                        type="file"
                        accept="application/pdf,.pdf"
                        disabled={submission.busy}
                        onChange={(event) => {
                          const file = event.currentTarget.files?.[0];
                          if (!file) return;
                          submission.reset("batch");
                          setFiles((current) =>
                            current.map((draft) =>
                              draft.id === item.id
                                ? { id: draft.id, file }
                                : draft
                            )
                          );
                          setError("");
                        }}
                      />
                    </label>
                  )}
                  <button
                    type="button"
                    disabled={submission.busy}
                    onClick={() => {
                      submission.reset("batch");
                      setFiles((current) =>
                        current.filter((draft) => draft.id !== item.id)
                      );
                    }}
                  >
                    Remove<span className="sr-only"> {item.file.name}</span>
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
        <ErrorMessage>{error}</ErrorMessage>
        {result && (
          <p className="notice success" role="status">
            {result}
          </p>
        )}
        <div>
          <button
            className="primary"
            disabled={
              submission.busy ||
              !files.length ||
              !position.effective_template_version_id
            }
          >
            Upload PDFs
          </button>
        </div>
      </form>
    </section>
  );
}

function CandidateCard({
  entry,
  manager,
  refresh,
}: {
  entry: Candidate;
  manager: boolean;
  refresh: Refresh;
}) {
  const { latest_attempt: attempt, available_artifact: artifact } = entry;
  const [replacement, setReplacement] = useState<File>();
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const submission = useSubmit();
  const path = `/candidates/${entry.candidate_id}`;

  function action(run: () => Promise<void>) {
    void submission.run(async () => {
      setError("");
      setResult("");
      try {
        await run();
      } catch (failure) {
        setError(message(failure));
      }
    });
  }

  return (
    <article className="surface candidate">
      <div className="candidate-main">
        <div className="title-row">
          <h3>{entry.latest_cv_filename}</h3>
          <Status state={attempt.state} />
        </div>
        <p className="muted">
          Generation {attempt.generation_number}
          {attempt.cv_revision_id !== entry.latest_cv_revision_id
            ? " used an earlier CV. A newer CV is saved."
            : " uses the latest saved CV."}
        </p>
        {attempt.next_attempt_at && (
          <p className="muted">
            Next attempt {readableDate(attempt.next_attempt_at)}
          </p>
        )}
        {attempt.error_code && (
          <p className="notice error">{jobError(attempt.error_code)}</p>
        )}
        {artifact ? (
          <div className="report-box">
            <a href={endpoint(path + "/report")}>Download Word report</a>
            <small>
              Generation {artifact.generation_number} · {artifact.filename}
            </small>
            {artifact.warning_code && (
              <p className="notice warning">{coverLetter}</p>
            )}
          </div>
        ) : (
          <p className="muted">
            The Word report will appear here after generation succeeds.
          </p>
        )}
      </div>
      <div className="candidate-actions">
        <form
          className="form-stack"
          onSubmit={(event) => {
            event.preventDefault();
            if (!replacement) return;
            const form = event.currentTarget;
            action(async () => {
              await mutate(path + "/cv-revisions", revision, {
                method: "POST",
                body: fileForm(replacement),
                key: submission.key("revision"),
              });
              submission.reset("revision");
              form.reset();
              setReplacement(undefined);
              setResult(
                "Replacement CV saved. Select Generate again to use it."
              );
              await refresh();
            });
          }}
        >
          <label>
            Replacement CV
            <input
              type="file"
              accept="application/pdf,.pdf"
              disabled={submission.busy}
              onChange={(event) => {
                submission.reset("revision");
                setReplacement(event.currentTarget.files?.[0]);
              }}
            />
          </label>
          <div className="actions">
            <button disabled={submission.busy || !replacement}>
              Save replacement
            </button>
            <button
              type="button"
              className="primary"
              disabled={submission.busy}
              onClick={() =>
                action(async () => {
                  await mutate(path + "/generations", generation, {
                    method: "POST",
                    key: submission.key("generation"),
                  });
                  submission.reset("generation");
                  setResult("Report generation queued.");
                  await refresh();
                })
              }
            >
              Generate again
            </button>
          </div>
        </form>
        {manager && (
          <button
            className="danger"
            disabled={submission.busy}
            onClick={() => {
              if (
                window.confirm(
                  "Delete this Candidate, all CV revisions, and all reports?"
                )
              ) {
                action(async () => {
                  await remove(path, "DELETE");
                  await refresh();
                });
              }
            }}
          >
            Delete Candidate
          </button>
        )}
        <ErrorMessage>{error}</ErrorMessage>
        {result && (
          <p className="notice success" role="status">
            {result}
          </p>
        )}
      </div>
    </article>
  );
}

function PositionView({ id, manager }: { id: string; manager: boolean }) {
  const [position, setPosition] = useState<Position>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const sequence = useRef(0);
  const submission = useSubmit();
  const router = useRouter();
  const path = `/positions/${encodeURIComponent(id)}`;

  function accept(value: Position) {
    sequence.current += 1;
    setPosition(value);
  }

  async function refresh(signal?: AbortSignal) {
    const request = ++sequence.current;
    try {
      const value = await read(path, positionDetail, signal);
      if (request === sequence.current && !signal?.aborted) setPosition(value);
    } catch (failure) {
      if (request === sequence.current && !signal?.aborted) {
        if (failure instanceof PortalError && failure.status === 404)
          setPosition(undefined);
        setError(message(failure));
      }
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    const request = ++sequence.current;
    read(path, positionDetail, controller.signal)
      .then((value) => {
        if (request === sequence.current) setPosition(value);
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setError(message(failure));
      });
    return () => controller.abort();
  }, [path]);

  usePolling(
    position?.candidates.some((entry) =>
      isPending(entry.latest_attempt.state)
    ) ?? false,
    refresh
  );

  async function conflict() {
    setNotice(
      "The active template changed. Review the current checklist before resubmitting. Any selected PDFs are still here."
    );
    await refresh();
  }

  return (
    <>
      <Link className="back-link" href="/">
        ← Positions
      </Link>
      <ErrorMessage>{error}</ErrorMessage>
      {notice && (
        <p className="notice warning" role="status">
          {notice}
        </p>
      )}
      {position ? (
        <>
          <header className="page-heading">
            <div>
              <h1>{position.job_title}</h1>
              <p className="muted">{position.hiring_company}</p>
            </div>
            {manager && (
              <button
                className="danger"
                disabled={submission.busy}
                onClick={() => {
                  if (
                    !window.confirm(
                      "Delete this Position and all its Candidate data and reports?"
                    )
                  )
                    return;
                  void submission.run(async () => {
                    try {
                      await remove(path, "DELETE");
                      router.push("/");
                    } catch (failure) {
                      setError(message(failure));
                    }
                  });
                }}
              >
                Delete Position
              </button>
            )}
          </header>
          <div className="position-tools">
            <KeepFields
              key={position.effective_template_version_id ?? "no-template"}
              position={position}
              onSave={(value) => {
                accept(value);
                setNotice("");
              }}
              onConflict={conflict}
            />
            <BatchUpload
              position={position}
              refresh={refresh}
              onConflict={conflict}
            />
          </div>
          <section className="candidate-list">
            <h2>
              Candidate reports{" "}
              <span className="count">{position.candidates.length}</span>
            </h2>
            {position.candidates.length ? (
              position.candidates.map((entry) => (
                <CandidateCard
                  key={entry.candidate_id}
                  entry={entry}
                  manager={manager}
                  refresh={refresh}
                />
              ))
            ) : (
              <p className="surface empty">
                Upload CVs to queue the first reports.
              </p>
            )}
          </section>
        </>
      ) : (
        !error && <p role="status">Loading Position…</p>
      )}
    </>
  );
}

export default function PositionPage() {
  const { id } = useParams<{ id: string }>();
  return (
    <PortalShell section="positions">
      {(account) => (
        <PositionView key={id} id={id} manager={account.role === "Manager"} />
      )}
    </PortalShell>
  );
}
