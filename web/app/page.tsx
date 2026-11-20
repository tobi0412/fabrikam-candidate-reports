"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { message, mutate, read } from "../lib/api";
import { positionList, positionSummary } from "../lib/contract";
import { ErrorMessage, PortalShell, readableDate } from "../lib/ui";
import { useSubmit } from "../lib/use-submit";

function Positions() {
  const [list, setList] =
    useState<ReturnType<typeof positionList.parse>["positions"]>();
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [load, setLoad] = useState(0);
  const submission = useSubmit();

  useEffect(() => {
    const controller = new AbortController();
    read("/positions", positionList, controller.signal)
      .then((data) => setList(data.positions))
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setError(message(failure));
      });
    return () => controller.abort();
  }, [load]);

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void submission.run(async () => {
      setError("");
      try {
        const saved = await mutate("/positions", positionSummary, {
          method: "POST",
          body: {
            job_title: data.get("job_title"),
            hiring_company: data.get("hiring_company"),
          },
          key: submission.key("position"),
        });
        submission.reset("position");
        setList((current) => [saved, ...(current ?? [])]);
        setCreating(false);
      } catch (failure) {
        setError(message(failure));
      }
    });
  }

  return (
    <>
      <header className="page-heading">
        <div>
          <h1>Positions</h1>
          <p className="muted">Prepare candidate reports for each shortlist.</p>
        </div>
        <button
          className="primary"
          onClick={() => setCreating(true)}
          disabled={creating || !list}
        >
          New Position
        </button>
      </header>
      <ErrorMessage>{error}</ErrorMessage>
      {creating && (
        <section className="surface">
          <h2>New Position</h2>
          <form
            onSubmit={create}
            onChange={() => submission.reset("position")}
            className="form-stack"
          >
            <div className="form-row">
              <label>
                Job title
                <input name="job_title" required disabled={submission.busy} />
              </label>
              <label>
                Hiring company
                <input
                  name="hiring_company"
                  required
                  disabled={submission.busy}
                />
              </label>
            </div>
            <div className="actions">
              <button className="primary" disabled={submission.busy}>
                Create Position
              </button>
              <button
                type="button"
                disabled={submission.busy}
                onClick={() => {
                  submission.reset("position");
                  setCreating(false);
                  setError("");
                }}
              >
                Cancel
              </button>
            </div>
          </form>
        </section>
      )}
      <section className="surface table-shell" aria-label="Position list">
        {list?.length ? (
          <table>
            <thead>
              <tr>
                <th>Job title</th>
                <th>Hiring company</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>
              {list.map((item) => (
                <tr key={item.position_id}>
                  <th scope="row">
                    <Link href={`/positions/${item.position_id}`}>
                      {item.job_title}
                    </Link>
                  </th>
                  <td>{item.hiring_company}</td>
                  <td className="muted">{readableDate(item.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <div className="empty">
            {list ? (
              "No Positions yet."
            ) : error ? (
              <button
                onClick={() => {
                  setError("");
                  setLoad(load + 1);
                }}
              >
                Reload Positions
              </button>
            ) : (
              <span role="status">Loading Positions…</span>
            )}
          </div>
        )}
      </section>
    </>
  );
}

export default function Home() {
  return <PortalShell section="positions">{() => <Positions />}</PortalShell>;
}
