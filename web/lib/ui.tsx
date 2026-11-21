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
  type SVGProps,
} from "react";
import { message, mutate, PortalError, read, remove } from "./api";
import { session, type JobState, type Session } from "./contract";
import { useSubmit } from "./use-submit";

export const jobLabel: Record<JobState, string> = {
  queued: "Queued",
  running: "Processing",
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

const dayFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const timeFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

export function DateLabel({
  value,
  withTime = false,
}: {
  value: string;
  withTime?: boolean;
}) {
  return (
    <time dateTime={value}>
      {(withTime ? timeFormat : dayFormat).format(new Date(value))}
    </time>
  );
}

const glyphs = {
  positions: "M3 7h18v13H3z M8 7V4h8v3 M3 12h18 M10 12v2h4v-2",
  templates: "M6 3h9l4 4v14H6z M14 3v5h5 M9 12h7 M9 16h7",
  plus: "M12 5v14 M5 12h14",
  arrow: "M5 12h14 M13 6l6 6-6 6",
  back: "M19 12H5 M11 6l-6 6 6 6",
  upload: "M12 16V4 M7 9l5-5 5 5 M4 15v5h16v-5",
  download: "M12 4v12 M7 11l5 5 5-5 M4 16v4h16v-4",
  search: "M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Z M14.2 14.2 20 20",
  logout: "M10 4H4v16h6 M8 12h12 M16 8l4 4-4 4",
};

export function Icon({
  name,
  ...props
}: { name: keyof typeof glyphs } & SVGProps<SVGSVGElement>) {
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      <path d={glyphs[name]} />
    </svg>
  );
}

export function Loading({ children }: { children: string }) {
  return (
    <p className="loading" role="status">
      <span aria-hidden="true" />
      {children}
    </p>
  );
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
      <span className="brand-name" translate="no">
        <strong>Fabrikam</strong>
        <small>Candidate Reports</small>
      </span>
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
            <input
              name="username"
              autoComplete="username"
              spellCheck={false}
              required
              disabled={submission.busy}
            />
          </label>
          <label>
            Password
            <input
              name="password"
              type="password"
              autoComplete="current-password"
              required
              disabled={submission.busy}
            />
          </label>
          <ErrorMessage>{error}</ErrorMessage>
          <button className="primary" disabled={submission.busy}>
            {submission.busy ? "Signing in…" : "Sign in"}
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
          {error ? (
            <ErrorMessage>{error}</ErrorMessage>
          ) : (
            <Loading>Opening your workspace…</Loading>
          )}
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
          <h1>Sign in</h1>
          <a className="button primary" href="/.auth/login/aad">
            Sign in with Microsoft
          </a>
        </div>
      </main>
    );
  if (account === null) return <SignIn onSignIn={setAccount} />;

  return (
    <div className="workspace">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <aside className="sidebar">
        <Brand />
        <nav aria-label="Workspace">
          <Link
            href="/"
            aria-current={section === "positions" ? "page" : undefined}
          >
            <Icon name="positions" /> Positions
          </Link>
          {account.role === "Manager" && (
            <Link
              href="/templates"
              aria-current={section === "templates" ? "page" : undefined}
            >
              <Icon name="templates" /> Templates
            </Link>
          )}
        </nav>
        <div className="account">
          <div className="account-name">
            <strong>{account.username}</strong>
            <span>{account.role}</span>
          </div>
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
            <Icon name="logout" /> {signOut.busy ? "Signing out…" : "Sign out"}
          </button>
        </div>
      </aside>
      <main className="content" id="main-content" tabIndex={-1}>
        <ErrorMessage>{error}</ErrorMessage>
        {children(account)}
      </main>
    </div>
  );
}
