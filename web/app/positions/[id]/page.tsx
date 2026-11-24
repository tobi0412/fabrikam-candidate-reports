"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  useEffect,
  useRef,
  useState,
  type DragEvent,
  type FormEvent,
} from "react";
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
import { PageSkeleton } from "../../../lib/page-skeleton";
import {
  ConfirmAction,
  DateLabel,
  ErrorMessage,
  Icon,
  isPending,
  jobError,
  Status,
  useAccount,
  usePolling,
  Workflow,
} from "../../../lib/ui";
import { useSubmit } from "../../../lib/use-submit";

type Refresh = () => Promise<void>;

type PdfDraft = { id: number; file: File; issue?: FileIssue["code"] };

const fileIssueMessage: Record<FileIssue["code"], string> = {
  file_too_large: "Exceeds 15 MiB.",
  invalid_pdf: "This PDF could not be read.",
  pdf_password_required: "Upload a PDF that opens without a password.",
  pdf_empty: "The PDF has no pages.",
  pdf_page_limit_exceeded: "Exceeds 10 pages.",
};

const cvLimitErrors: Record<string, string> = {
  model_request_over_budget: "The CV exceeded the model's processing budget.",
  pdf_page_limit_exceeded: fileIssueMessage.pdf_page_limit_exceeded,
};

const sizeFormat = new Intl.NumberFormat(undefined, {
  maximumFractionDigits: 1,
});

function BatchUpload({
  position,
  refresh,
  manager,
  showShortlist,
}: {
  position: Position;
  refresh: Refresh;
  manager: boolean;
  showShortlist: () => void;
}) {
  const [files, setFiles] = useState<PdfDraft[]>([]);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const sequence = useRef(0);
  const dragDepth = useRef(0);
  const [dragging, setDragging] = useState(false);
  const submission = useSubmit();

  function dragOver(event: DragEvent<HTMLDivElement>) {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = submission.busy ? "none" : "copy";
  }

  function changeFiles(added: FileList | null) {
    if (submission.busy || !added?.length) return;
    const incoming = Array.from(added, (file) => ({
      id: ++sequence.current,
      file,
    }));
    submission.reset("batch");
    setFiles((current) => [...current, ...incoming]);
    setError("");
  }

  function applyIssues(issues: FileIssue[]) {
    setFiles([
      ...files.filter((item) => item.issue),
      ...issues.flatMap(({ file_index, code }) => {
        const original = queued[file_index];
        return original ? [{ ...original, issue: code }] : [];
      }),
    ]);
  }

  const queued = files.filter((item) => !item.issue);

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!queued.length) return;
    const data = new FormData();
    for (const { file } of queued) data.append("files", file);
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
            ? "1 CV uploaded."
            : `${saved.accepted.length} CVs uploaded.`
        );
        await refresh();
      } catch (failure) {
        setError(message(failure));
        if (!(failure instanceof PortalError)) return;
        if (failure.code === "invalid_batch") applyIssues(failure.issues);
        if (failure.code === "no_active_template") await refresh();
      }
    });
  }

  return (
    <section className="surface upload-panel" aria-labelledby="upload-title">
      <div className="panel-heading">
        <h2 id="upload-title" tabIndex={-1}>
          Upload CVs
        </h2>
        <p className="muted">PDF · Up to 10 pages and 15 MiB per file</p>
      </div>
      {!position.active_template_version_id && (
        <p className="notice warning">
          A Manager must activate a template before reports can be generated.{" "}
          {manager && <Link href="/templates">Manage templates</Link>}
        </p>
      )}
      <form onSubmit={upload} className="form-stack">
        <div className="upload-controls">
          <div
            className={`drop-zone${dragging ? " dragging" : ""}`}
            onDragEnter={(event) => {
              if (
                !event.dataTransfer.types.includes("Files") ||
                submission.busy
              )
                return;
              event.preventDefault();
              dragDepth.current += 1;
              setDragging(true);
            }}
            onDragOver={dragOver}
            onDragLeave={() => {
              dragDepth.current = Math.max(0, dragDepth.current - 1);
              if (!dragDepth.current) setDragging(false);
            }}
            onDrop={(event) => {
              event.preventDefault();
              dragDepth.current = 0;
              setDragging(false);
              changeFiles(event.dataTransfer.files);
            }}
          >
            <Icon name="upload" />
            <label className="file-button">
              Add PDF files
              <input
                type="file"
                name="files"
                accept="application/pdf,.pdf"
                multiple
                disabled={submission.busy}
                onChange={(event) => {
                  changeFiles(event.currentTarget.files);
                  event.currentTarget.value = "";
                }}
              />
            </label>
            <span className="muted drop-copy">or drop them here</span>
          </div>
        </div>
        {files.length > 0 && (
          <ul className="draft-files">
            {files.map((item) => (
              <li key={item.id}>
                <div>
                  <strong>{item.file.name}</strong>
                  <small className="file-size">
                    {sizeFormat.format(item.file.size / 1024)} KiB
                  </small>
                  {item.issue && (
                    <span className="file-issue">
                      {fileIssueMessage[item.issue]}
                    </span>
                  )}
                </div>
                <div className="actions">
                  {item.issue && (
                    <label className="file-button">
                      Replace<span className="sr-only"> {item.file.name}</span>
                      <input
                        type="file"
                        name="replacement_file"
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
        <div className="upload-footer">
          <span className="muted" role="status">
            {queued.length
              ? `${queued.length} ${queued.length === 1 ? "PDF" : "PDFs"} selected`
              : "Select PDFs to start a report for each candidate."}
          </span>
          <button
            className="primary"
            disabled={submission.busy || !queued.length}
          >
            {submission.busy ? "Uploading PDFs…" : "Upload & generate"}
          </button>
        </div>
        <ErrorMessage>{error}</ErrorMessage>
        <div role="status" className="upload-status">
          {submission.busy ? (
            <div className="upload-progress">
              <progress aria-label="Uploading CVs" />
              <span>
                Submitting {queued.length}{" "}
                {queued.length === 1 ? "PDF" : "PDFs"}…
              </span>
            </div>
          ) : (
            result && (
              <p className="notice success">
                {result}{" "}
                <a href="#shortlist-title" onClick={showShortlist}>
                  View shortlist
                </a>
                .{" "}
                {files.some((item) => item.issue) &&
                  "Review the rejected PDFs above."}
              </p>
            )
          )}
        </div>
      </form>
    </section>
  );
}

function CandidateCard({
  entry,
  manager,
  refresh,
  focusShortlist,
  hidden,
}: {
  entry: Candidate;
  manager: boolean;
  refresh: Refresh;
  focusShortlist: () => void;
  hidden: boolean;
}) {
  const { latest_attempt: attempt, available_artifact: artifact } = entry;
  const [replacement, setReplacement] = useState<File>();
  const [result, setResult] = useState("");
  const [error, setError] = useState("");
  const submission = useSubmit();
  const path = `/candidates/${entry.candidate_id}`;
  const controls = useRef<HTMLDetailsElement>(null);
  const changedCv = attempt.cv_revision_id !== entry.latest_cv_revision_id;
  const rejected = attempt.error_code === "not_a_cv" && !changedCv;
  const cvLimitError = attempt.error_code && cvLimitErrors[attempt.error_code];
  const needsReplacement = rejected || (Boolean(cvLimitError) && !changedCv);
  const priorReport =
    artifact && artifact.generation_number !== attempt.generation_number;

  useEffect(() => {
    if (needsReplacement && controls.current) controls.current.open = true;
  }, [needsReplacement]);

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
    <article
      className="candidate"
      aria-labelledby={`${entry.candidate_id}-title`}
      hidden={hidden}
    >
      <div className="candidate-row">
        <div className="candidate-file">
          <Icon name="templates" className="document-icon" />
          <div>
            <h3 id={`${entry.candidate_id}-title`}>
              {entry.latest_cv_filename}
            </h3>
            <p className="muted">
              {changedCv
                ? `Generation ${attempt.generation_number} used an earlier CV. A newer CV is saved.`
                : `Generation ${attempt.generation_number}`}
            </p>
          </div>
        </div>
        <div className="attempt" role="status" aria-label="Latest attempt">
          <Status
            state={attempt.state}
            label={attempt.state === "succeeded" ? "Report ready" : undefined}
          />
          {attempt.next_attempt_at && (
            <small>
              Next attempt{" "}
              <DateLabel value={attempt.next_attempt_at} withTime />
            </small>
          )}
        </div>
        <div className="report-cell">
          {artifact ? (
            <>
              <a className="download-link" href={endpoint(path + "/report")}>
                <Icon name="download" /> Download Word report
              </a>
              {priorReport && (
                <small className="prior-report">Last successful report</small>
              )}
              <small>
                {artifact.filename} (generation {artifact.generation_number})
              </small>
            </>
          ) : (
            <span className="muted">
              {isPending(attempt.state)
                ? "Available when ready"
                : "No report available"}
            </span>
          )}
        </div>
      </div>
      {attempt.error_code &&
        (attempt.error_code !== "not_a_cv" || rejected) && (
          <p className="notice error candidate-error" role="status">
            {cvLimitError || jobError(attempt.error_code)}
            {cvLimitError &&
              (changedCv
                ? " Select Generate again to use the saved replacement."
                : " Upload a shorter CV and generate again.")}
          </p>
        )}
      <details className="candidate-actions" ref={controls}>
        <summary>Manage candidate</summary>
        <div className="candidate-controls">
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
            <div className="file-selection">
              <label className="file-button">
                Choose replacement CV
                <input
                  type="file"
                  name="file"
                  accept="application/pdf,.pdf"
                  disabled={submission.busy}
                  onChange={(event) => {
                    submission.reset("revision");
                    setReplacement(event.currentTarget.files?.[0]);
                  }}
                />
              </label>
              {replacement && <small>{replacement.name}</small>}
            </div>
            <div className="actions">
              <button disabled={submission.busy || !replacement}>
                Save replacement
              </button>
              <button
                type="button"
                className="primary"
                disabled={submission.busy || rejected || !!replacement}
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
                {attempt.state === "failed" &&
                attempt.error_code !== "not_a_cv" &&
                !changedCv
                  ? "Retry generation"
                  : "Generate again"}
              </button>
            </div>
          </form>
          {manager && (
            <ConfirmAction
              label="Delete candidate"
              cancelLabel="Keep candidate"
              pendingLabel="Deleting candidate…"
              description={`This permanently deletes ${entry.latest_cv_filename}, its CV revisions, and all reports for this candidate.`}
              disabled={submission.busy}
              onConfirm={async () => {
                await remove(path, "DELETE");
                await refresh();
              }}
              afterConfirm={focusShortlist}
            />
          )}
          <ErrorMessage>{error}</ErrorMessage>
          <div role="status">
            {submission.busy ? (
              <span>Saving changes…</span>
            ) : (
              result && <p className="notice success">{result}</p>
            )}
          </div>
        </div>
      </details>
    </article>
  );
}

const reportFilters = [
  { id: "all", label: "All candidates" },
  { id: "inProgress", label: "In progress" },
  { id: "available", label: "Reports ready" },
  { id: "attention", label: "Needs attention" },
] as const;

function PositionView({ id, manager }: { id: string; manager: boolean }) {
  const [position, setPosition] = useState<Position>();
  const [error, setError] = useState("");
  const [filter, setFilter] =
    useState<(typeof reportFilters)[number]["id"]>("all");
  const sequence = useRef(0);
  const router = useRouter();
  const shortlistHeading = useRef<HTMLHeadingElement>(null);
  const path = `/positions/${encodeURIComponent(id)}`;

  async function refresh(signal?: AbortSignal) {
    const request = ++sequence.current;
    try {
      const value = await read(path, positionDetail, signal);
      if (request === sequence.current && !signal?.aborted) {
        setPosition(value);
        setError("");
      }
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
    void refresh(controller.signal);
    return () => controller.abort();
  }, [path]);

  usePolling(
    position?.candidates.some((entry) =>
      isPending(entry.latest_attempt.state)
    ) ?? false,
    refresh
  );

  const candidates = position?.candidates ?? [];
  const reports = {
    all: candidates,
    inProgress: candidates.filter(({ latest_attempt }) =>
      isPending(latest_attempt.state)
    ),
    available: candidates.filter(
      ({ available_artifact }) => available_artifact
    ),
    attention: candidates.filter(
      ({ latest_attempt, latest_cv_revision_id }) =>
        !isPending(latest_attempt.state) &&
        (latest_attempt.state === "failed" ||
          latest_attempt.cv_revision_id !== latest_cv_revision_id)
    ),
  };
  const visible = new Set(reports[filter]);

  return (
    <>
      <Link className="back-link" href="/">
        <Icon name="back" /> All positions
      </Link>
      <ErrorMessage>{error}</ErrorMessage>
      {position ? (
        <>
          <header className="page-heading">
            <div>
              <h1 id="position-title" tabIndex={-1}>
                {position.job_title}
              </h1>
              <p className="muted position-meta">
                <span>{position.hiring_company}</span>
                <span>
                  Created <DateLabel value={position.created_at} />
                </span>
              </p>
            </div>
            {manager && (
              <ConfirmAction
                label="Delete position"
                cancelLabel="Keep position"
                pendingLabel="Deleting position…"
                description={`This permanently deletes ${position.job_title} and every candidate, CV, and report in its shortlist.`}
                onConfirm={() => remove(path, "DELETE")}
                afterConfirm={() => router.push("/")}
              />
            )}
          </header>
          <Workflow
            label="Candidate report workflow"
            steps={[
              {
                label: "Position",
                description: position.hiring_company,
                href: "#position-title",
              },
              {
                label: "Upload CVs",
                description: "Add candidate PDFs",
                href: "#upload-title",
              },
              {
                label: "Download Word reports",
                description: "Find available reports in the shortlist",
                href: "#shortlist-title",
              },
            ]}
          />
          <BatchUpload
            position={position}
            refresh={refresh}
            manager={manager}
            showShortlist={() => setFilter("all")}
          />
          <section
            className="surface table-shell shortlist"
            aria-labelledby="shortlist-title"
          >
            <div className="section-toolbar">
              <h2 id="shortlist-title" tabIndex={-1} ref={shortlistHeading}>
                Candidate shortlist
              </h2>
              <span className="count" role="status">
                {visible.size}
                {filter !== "all" && ` of ${candidates.length}`}{" "}
                {candidates.length === 1 ? "candidate" : "candidates"}
              </span>
            </div>
            {candidates.length ? (
              <>
                <div
                  className="shortlist-progress"
                  role="group"
                  aria-label="Filter by report progress"
                >
                  {reportFilters.map(({ id, label }) => (
                    <button
                      key={id}
                      type="button"
                      aria-pressed={filter === id}
                      onClick={() => setFilter(id)}
                    >
                      {label} <span>{reports[id].length}</span>
                    </button>
                  ))}
                </div>
                {visible.size ? (
                  <div
                    className="candidate-row shortlist-columns"
                    aria-hidden="true"
                  >
                    <span>CV filename</span>
                    <span>Generation status</span>
                    <span>Word report</span>
                  </div>
                ) : (
                  <p className="empty">No candidates match this filter.</p>
                )}
                {candidates.map((entry) => (
                  <CandidateCard
                    key={entry.candidate_id}
                    entry={entry}
                    manager={manager}
                    refresh={refresh}
                    focusShortlist={() => shortlistHeading.current?.focus()}
                    hidden={!visible.has(entry)}
                  />
                ))}
              </>
            ) : (
              <p className="empty">
                The shortlist is empty. Add PDFs above to queue the first
                reports.
              </p>
            )}
          </section>
        </>
      ) : error ? (
        <button onClick={() => void refresh()}>Reload position</button>
      ) : (
        <PageSkeleton page="position" />
      )}
    </>
  );
}

export default function PositionPage() {
  const { id } = useParams<{ id: string }>();
  const account = useAccount();
  return <PositionView key={id} id={id} manager={account.role === "Manager"} />;
}
