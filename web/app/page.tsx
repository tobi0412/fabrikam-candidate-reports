"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { message, mutate, read } from "../lib/api";
import { positionList, positionSummary } from "../lib/contract";
import {
  DateLabel,
  ErrorMessage,
  Icon,
  Loading,
  PortalShell,
  Workflow,
} from "../lib/ui";
import { useSubmit } from "../lib/use-submit";

const positionFields = [
  { name: "job_title", label: "Job title", error: "Enter a job title." },
  {
    name: "hiring_company",
    label: "Hiring company",
    error: "Enter a hiring company.",
  },
] as const;

function Positions() {
  const [list, setList] =
    useState<ReturnType<typeof positionList.parse>["positions"]>();
  const [creating, setCreating] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [load, setLoad] = useState(0);
  const [search, setSearch] = useState(
    () => new URLSearchParams(window.location.search).get("q") ?? ""
  );
  const [created, setCreated] =
    useState<ReturnType<typeof positionSummary.parse>>();
  const [invalid, setInvalid] = useState<string[]>([]);
  const createButton = useRef<HTMLButtonElement>(null);
  const firstField = useRef<HTMLInputElement>(null);
  const returnFocus = useRef(false);
  const submission = useSubmit();

  useEffect(() => {
    const controller = new AbortController();
    read("/positions", positionList, controller.signal)
      .then((data) => setList(data.positions))
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setLoadError(message(failure));
      });
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    if (!creating && !submission.busy && returnFocus.current) {
      returnFocus.current = false;
      createButton.current?.focus();
    }
  }, [creating, submission.busy]);

  useEffect(() => {
    if (creating && matchMedia("(pointer: fine)").matches)
      firstField.current?.focus();
  }, [creating]);

  function changeSearch(value: string) {
    setSearch(value);
    const url = new URL(window.location.href);
    if (value) url.searchParams.set("q", value);
    else url.searchParams.delete("q");
    window.history.replaceState(null, "", url);
  }

  function closeForm() {
    submission.reset("position");
    setCreating(false);
    setInvalid([]);
    setSaveError("");
    returnFocus.current = true;
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const jobTitle = String(data.get("job_title") ?? "").trim();
    const company = String(data.get("hiring_company") ?? "").trim();
    const errors = positionFields.filter(
      ({ name }) => !(name === "job_title" ? jobTitle : company)
    );
    setInvalid(errors.map(({ name }) => name));
    const firstError = errors[0];
    if (firstError) {
      const control = form.elements.namedItem(firstError.name);
      if (control instanceof HTMLInputElement) control.focus();
      return;
    }
    void submission.run(async () => {
      setSaveError("");
      try {
        const saved = await mutate("/positions", positionSummary, {
          method: "POST",
          body: { job_title: jobTitle, hiring_company: company },
          key: submission.key("position"),
        });
        setList((current) => [
          saved,
          ...(current ?? []).filter(
            (item) => item.position_id !== saved.position_id
          ),
        ]);
        changeSearch("");
        setCreated(saved);
        closeForm();
      } catch (failure) {
        setSaveError(message(failure));
      }
    });
  }

  const query = search.trim().toLocaleLowerCase();
  const visible = list?.filter(
    ({ job_title, hiring_company }) =>
      !query ||
      [job_title, hiring_company].some((value) =>
        value.toLocaleLowerCase().includes(query)
      )
  );

  return (
    <>
      <header className="page-heading">
        <div>
          <h1>Positions</h1>
          <p className="muted">
            Manage shortlists and candidate reports by position.
          </p>
        </div>
        <button
          type="button"
          ref={createButton}
          className="primary"
          aria-expanded={creating}
          aria-controls={creating ? "position-create" : undefined}
          onClick={() => {
            if (creating) closeForm();
            else {
              setCreated(undefined);
              setCreating(true);
            }
          }}
          disabled={!list || submission.busy}
        >
          <Icon name="plus" /> New position
        </button>
      </header>
      <Workflow
        label="Candidate report workflow"
        steps={[
          {
            label: "Open a shortlist",
            description: "Choose or create a position",
          },
          {
            label: "Upload CVs",
            description: "Add one or more candidate PDFs",
          },
          {
            label: "Download Word reports",
            description: "Open and edit the reports in Word",
          },
        ]}
      />
      {created && (
        <div className="notice success created-position">
          <p role="status">
            <Icon name="check" /> <strong>{created.job_title}</strong> created.
          </p>
          <Link href={`/positions/${created.position_id}`}>Open shortlist</Link>
        </div>
      )}
      {creating && (
        <section
          id="position-create"
          className="surface create-position"
          aria-labelledby="create-title"
        >
          <h2 id="create-title">New position</h2>
          <form
            onSubmit={create}
            noValidate
            className="form-stack"
            onKeyDown={(event) => {
              if (event.key === "Escape" && !submission.busy) closeForm();
            }}
          >
            <div className="form-row">
              {positionFields.map(({ name, label, error }, index) => (
                <div className="field" key={name}>
                  <label htmlFor={name}>{label}</label>
                  <input
                    id={name}
                    ref={index === 0 ? firstField : undefined}
                    name={name}
                    autoComplete="off"
                    required
                    disabled={submission.busy}
                    aria-invalid={invalid.includes(name) || undefined}
                    aria-describedby={name + "-error"}
                    onChange={(event) => {
                      submission.reset("position");
                      setSaveError("");
                      if (event.currentTarget.value.trim()) {
                        setInvalid((current) =>
                          current.filter((field) => field !== name)
                        );
                      }
                    }}
                    onBlur={(event) => {
                      if (
                        event.currentTarget.value.length &&
                        !event.currentTarget.value.trim()
                      ) {
                        setInvalid((current) =>
                          current.includes(name) ? current : [...current, name]
                        );
                      }
                    }}
                  />
                  <span
                    className="field-error"
                    id={name + "-error"}
                    aria-live="polite"
                  >
                    {invalid.includes(name) ? error : ""}
                  </span>
                </div>
              ))}
            </div>
            <ErrorMessage>{saveError}</ErrorMessage>
            <div className="actions">
              <button className="primary" disabled={submission.busy}>
                {submission.busy ? "Creating position…" : "Create position"}
              </button>
              <button
                type="button"
                disabled={submission.busy}
                onClick={closeForm}
              >
                Cancel
              </button>
            </div>
          </form>
        </section>
      )}

      <section className="surface table-shell" aria-labelledby="position-list">
        <div className="section-toolbar">
          <h2 id="position-list">Position directory</h2>
          {!!list?.length && (
            <label className="search">
              <span className="sr-only">Search Positions</span>
              <Icon name="search" />
              <input
                type="search"
                name="q"
                autoComplete="off"
                value={search}
                placeholder="Search title or company…"
                onChange={(event) => changeSearch(event.currentTarget.value)}
              />
            </label>
          )}
        </div>
        {visible?.length ? (
          <table className="position-table">
            <thead>
              <tr>
                <th scope="col">Job title</th>
                <th scope="col">Hiring company</th>
                <th scope="col">Created</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((item) => (
                <tr key={item.position_id}>
                  <th scope="row">
                    <Link href={`/positions/${item.position_id}`}>
                      <Icon name="positions" className="position-icon" />
                      <span>{item.job_title}</span>
                      <Icon name="arrow" className="row-arrow" />
                    </Link>
                  </th>
                  <td className="company-cell">{item.hiring_company}</td>
                  <td className="date-cell">
                    <DateLabel value={item.created_at} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <div className="empty">
            {list ? (
              list.length ? (
                <>
                  <p>No positions match your search.</p>
                  <button type="button" onClick={() => changeSearch("")}>
                    Clear search
                  </button>
                </>
              ) : (
                <p>
                  <strong>No positions yet.</strong> Select New position to
                  start a shortlist.
                </p>
              )
            ) : loadError ? (
              <>
                <ErrorMessage>{loadError}</ErrorMessage>
                <button
                  onClick={() => {
                    setLoadError("");
                    setLoad((current) => current + 1);
                  }}
                >
                  Reload positions
                </button>
              </>
            ) : (
              <Loading>Loading positions…</Loading>
            )}
          </div>
        )}
        {list && (
          <div className="table-footer" role="status">
            {visible?.length ?? 0}
            {query ? ` of ${list.length}` : ""}{" "}
            {(query ? list.length : visible?.length) === 1
              ? "position"
              : "positions"}
          </div>
        )}
      </section>
    </>
  );
}

export default function Home() {
  return <PortalShell section="positions">{() => <Positions />}</PortalShell>;
}
