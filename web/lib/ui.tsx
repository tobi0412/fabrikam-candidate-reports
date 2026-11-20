"use client";

import Link from "next/link";
import {
  createContext,
  useContext,
  useEffect,
  useEffectEvent,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import { message, mutate, PortalError, read, remove } from "./api";
import { session, type JobState, type Session } from "./contract";
import { useSubmit } from "./use-submit";

export const jobLabel: Record<JobState, string> = {
  queued: "Queued",
  running: "Running",
  retry_wait: "Waiting to retry",
  succeeded: "Succeeded",
  failed: "Failed",
};

const jobErrors: Record<string, string> = {
  internal_error: "The job encountered an unexpected error.",
  model_rate_limited: "The model remained rate limited after two retries.",
  model_request_over_budget: "A model request exceeded the processing budget.",
  model_call_failed: "The model request failed.",
  invalid_extraction_result: "The CV extraction could not be validated.",
  not_a_cv: "Upload the candidate's full CV to generate a report.",
  report_render_failed: "The Word report could not be generated.",
  template_analysis_failed: "The template mapping could not be analyzed.",
};

export function jobError(code: string) {
  return jobErrors[code] ?? "The job could not be completed.";
}

export function isPending(state: JobState | null) {
  return state === "queued" || state === "running" || state === "retry_wait";
}

export function readableDate(value: string) {
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

export function Status({ state }: { state: JobState }) {
  return (
    <span className={`status ${state}`}>
      <span aria-hidden="true" />
      {jobLabel[state]}
    </span>
  );
}

export function ErrorMessage({ children }: { children: string }) {
  return children ? (
    <p className="notice error" role="alert">
      {children}
    </p>
  ) : null;
}

export function usePolling(
  active: boolean,
  refresh: (signal: AbortSignal) => Promise<void>
) {
  const tick = useEffectEvent(refresh);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        await tick(controller.signal);
      } catch {
        // An interrupted refresh can retry without clearing the current view.
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 1800);
    };
    timer = setTimeout(poll, 1200);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [active]);
}

function Brand() {
  return (
    <Link href="/" className="brand">
      <span aria-hidden="true">F</span>
      <strong>Fabrikam</strong>
    </Link>
  );
}

function SignIn({ onSignIn }: { onSignIn: (value: Session) => void }) {
  const [error, setError] = useState("");
  const submission = useSubmit();

  function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void submission.run(async () => {
      setError("");
      try {
        onSignIn(
          await mutate("/session", session, {
            method: "POST",
            body: {
              username: data.get("username"),
              password: data.get("password"),
            },
          })
        );
        form.reset();
      } catch (failure) {
        setError(message(failure));
      }
    });
  }

  return (
    <main className="login">
      <div className="login-panel">
        <Brand />
        <h1>Candidate reports</h1>
        <p className="muted">Sign in to your Fabrikam workspace.</p>
        <form onSubmit={signIn} className="form-stack">
          <label>
            Username
            <input name="username" autoComplete="username" required />
          </label>
          <label>
            Password
            <input
              name="password"
              type="password"
              autoComplete="current-password"
              required
            />
          </label>
          <ErrorMessage>{error}</ErrorMessage>
          <button className="primary" disabled={submission.busy}>
            Sign in
          </button>
        </form>
      </div>
    </main>
  );
}

const EntraSignIn = createContext(false);

export function AuthMode({
  entra,
  children,
}: {
  entra: boolean;
  children: ReactNode;
}) {
  return <EntraSignIn.Provider value={entra}>{children}</EntraSignIn.Provider>;
}

export function PortalShell({
  section,
  children,
}: {
  section: "positions" | "templates";
  children: (account: Session) => ReactNode;
}) {
  const entra = useContext(EntraSignIn);
  const [account, setAccount] = useState<Session | null | undefined>(undefined);
  const [error, setError] = useState("");
  const [load, setLoad] = useState(0);
  const signOut = useSubmit();
  useEffect(() => {
    const controller = new AbortController();
    read("/session", session, controller.signal)
      .then(setAccount)
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        if (failure instanceof PortalError && failure.status === 401)
          setAccount(null);
        else setError(message(failure));
      });
    const expire = () => {
      setError("");
      setAccount(null);
    };
    window.addEventListener("fabrikam:expired", expire);
    return () => {
      controller.abort();
      window.removeEventListener("fabrikam:expired", expire);
    };
  }, [load]);

  if (account === undefined) {
    return (
      <main className="login">
        <div className="login-panel">
          <Brand />
          <p role="status">{error || "Opening your workspace…"}</p>
          {entra && error && <a href="/.auth/logout">Sign out of Microsoft</a>}
          {error && (
            <button
              onClick={() => {
                setError("");
                setLoad(load + 1);
              }}
            >
              Try again
            </button>
          )}
        </div>
      </main>
    );
  }

  if (account === null && entra)
    return (
      <main className="login">
        <div className="login-panel">
          <Brand />
          <a href="/.auth/login/aad">Sign in with Microsoft</a>
        </div>
      </main>
    );
  if (account === null) return <SignIn onSignIn={setAccount} />;

  return (
    <div className="workspace">
      <aside className="sidebar">
        <Brand />
        <nav aria-label="Workspace">
          <Link
            href="/"
            aria-current={section === "positions" ? "page" : undefined}
          >
            Positions
          </Link>
          {account.role === "Manager" && (
            <Link
              href="/templates"
              aria-current={section === "templates" ? "page" : undefined}
            >
              Templates
            </Link>
          )}
        </nav>
        <div className="account">
          <strong>{account.username}</strong>
          <span>{account.role}</span>
          <button
            disabled={signOut.busy}
            onClick={() =>
              void signOut.run(async () => {
                try {
                  if (entra) {
                    window.location.assign("/.auth/logout");
                    return;
                  }
                  await remove("/session", "DELETE");
                  setAccount(null);
                } catch (failure) {
                  setError(message(failure));
                }
              })
            }
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="content">
        <ErrorMessage>{error}</ErrorMessage>
        {children(account)}
      </main>
    </div>
  );
}
