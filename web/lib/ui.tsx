"use client";

import jobErrorMessages from "./job-errors.json";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  useContext,
  useEffect,
  useEffectEvent,
  useId,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
  type SVGProps,
} from "react";
import { message, mutate, PortalError, read, remove } from "./api";
import {
  session,
  type JobState,
  type Proposal,
  type Session,
} from "./contract";
import { PageSkeleton, workspacePage } from "./page-skeleton";
import { ToastProvider } from "./toast";
import { useSubmit } from "./use-submit";

const jobLabel: Record<JobState, string> = {
  queued: "Queued",
  running: "Processing",
  retry_wait: "Waiting to retry",
  succeeded: "Succeeded",
  failed: "Failed",
};

const jobErrors: Readonly<Record<string, string>> = jobErrorMessages;

export function jobError(code: string) {
  return Object.hasOwn(jobErrors, code)
    ? jobErrors[code] + " (" + code + ")"
    : "The job failed with an unrecognized error code.";
}

type PendingState = Extract<JobState, "queued" | "running" | "retry_wait">;

export function isPending(state: JobState | null): state is PendingState {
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
  pencil: "M4 20l4.3-1 12-12-3.4-3.4-12 12L4 20Zm11-14 3.4 3.4",
  grip: "M9 5h.5M14.5 5h.5M9 12h.5M14.5 12h.5M9 19h.5M14.5 19h.5",
  cross: "M6 6l12 12M18 6 6 18",
  plus: "M12 5v14 M5 12h14",
  arrow: "M5 12h14 M13 6l6 6-6 6",
  back: "M19 12H5 M11 6l-6 6 6 6",
  upload: "M12 16V4 M7 9l5-5 5 5 M4 15v5h16v-5",
  download: "M12 4v12 M7 11l5 5 5-5 M4 16v4h16v-4",
  search: "M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Z M14.2 14.2 20 20",
  logout: "M10 4H4v16h6 M8 12h12 M16 8l4 4-4 4",
  check: "m5 12 4 4L19 6",
  warning: "M12 4 3 20h18L12 4Z M12 10v4 M12 17h.01",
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

const jobFeedback = {
  report: {
    queued: "Waiting to start preparing the Word report.",
    running: "Using the CV and template to prepare the Word report.",
    retry_wait: "Report preparation will retry automatically.",
  },
  analysis: {
    queued: "Waiting to start reviewing the Word template.",
    running: "Reading the Word template and identifying fields.",
    retry_wait: "Template analysis will retry automatically.",
  },
  correction: {
    queued: "Waiting to start checking your correction.",
    running: "Checking your correction against the template.",
    retry_wait: "The correction request will retry automatically.",
  },
} satisfies Record<string, Record<PendingState, string>>;

const milestoneFeedback = {
  checking_fields: "Checking where the proposed fields belong in the template.",
  preparing_review: "Preparing the proposed fields for your review.",
} satisfies Record<NonNullable<Proposal["analysis_milestone"]>, string>;

export function JobStatus({
  job,
  state,
  nextAttemptAt,
}: {
  job:
    | { kind: "report" | "correction" }
    | {
        kind: "analysis";
        milestone: Proposal["analysis_milestone"];
        fieldCount: Proposal["analysis_field_count"];
      };
  state: JobState;
  nextAttemptAt?: string | null;
}) {
  const active = isPending(state);
  const milestone =
    state === "running" && job.kind === "analysis" && job.milestone;
  const fieldCount =
    milestone && job.kind === "analysis" ? job.fieldCount : null;
  const label =
    state === "succeeded" && job.kind === "report"
      ? "Report ready"
      : jobLabel[state];
  return (
    <div className="job-feedback">
      <span className={`status ${state}`}>
        <span
          className={active ? "job-spinner" : undefined}
          aria-hidden="true"
        />
        {label}
      </span>
      {active ? (
        <small>
          {milestone
            ? milestoneFeedback[milestone]
            : jobFeedback[job.kind][state]}
        </small>
      ) : null}
      {typeof fieldCount === "number" ? (
        <small>
          {fieldCount} {fieldCount === 1 ? "field" : "fields"} in the proposed
          draft
        </small>
      ) : null}
      {state === "retry_wait" && nextAttemptAt ? (
        <small>
          Next attempt <DateLabel value={nextAttemptAt} withTime />
        </small>
      ) : null}
    </div>
  );
}

export function ErrorMessage({ children }: { children: string }) {
  return children ? (
    <p className="notice error" role="alert">
      {children}
    </p>
  ) : null;
}

export function Workflow({
  label,
  steps,
}: {
  label: string;
  steps: {
    label: string;
    description: string;
    href?: string;
  }[];
}) {
  return (
    <ol className="workflow" role="list" aria-label={label}>
      {steps.map((step, index) => {
        const content = (
          <>
            <span className="step-number" aria-hidden="true">
              {index + 1}
            </span>
            <span className="step-text">
              <strong>{step.label}</strong>
              <small>{step.description}</small>
            </span>
          </>
        );
        return (
          <li key={step.label}>
            {step.href ? (
              <a href={step.href}>{content}</a>
            ) : (
              <div>{content}</div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

export function ConfirmAction({
  label,
  cancelLabel,
  description,
  pendingLabel,
  disabled = false,
  onOpen,
  onConfirm,
  afterConfirm,
}: {
  label: string;
  cancelLabel: string;
  description: string;
  pendingLabel: string;
  disabled?: boolean;
  onOpen?: () => void;
  onConfirm: () => Promise<void>;
  afterConfirm?: () => void;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const submission = useSubmit();
  const [error, setError] = useState("");

  function dismiss() {
    dialog.current?.close();
    trigger.current?.focus();
  }

  return (
    <>
      <button
        className="danger"
        type="button"
        disabled={disabled || submission.busy}
        aria-haspopup="dialog"
        onClick={() => {
          setError("");
          onOpen?.();
          dialog.current?.showModal();
          cancel.current?.focus();
        }}
        ref={trigger}
      >
        {label}
      </button>
      <dialog
        className="confirmation"
        aria-labelledby={id + "-title"}
        aria-describedby={id + "-description"}
        ref={dialog}
        onCancel={(event) => {
          event.preventDefault();
          if (!submission.busy) dismiss();
        }}
      >
        <div className="confirmation-heading">
          <Icon name="warning" />
          <h2 id={id + "-title"}>{label}?</h2>
        </div>
        <p id={id + "-description"} className="muted">
          {description}
        </p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void submission.run(async () => {
              setError("");
              try {
                await onConfirm();
                dialog.current?.close();
                afterConfirm?.();
              } catch (failure) {
                setError(message(failure));
              }
            });
          }}
        >
          <ErrorMessage>{error}</ErrorMessage>
          <div className="confirmation-pending" role="status">
            {submission.busy ? pendingLabel : ""}
          </div>
          <div className="actions">
            <button
              ref={cancel}
              type="button"
              aria-disabled={submission.busy || undefined}
              onClick={() => {
                if (!submission.busy) dismiss();
              }}
            >
              {cancelLabel}
            </button>
            <button className="danger-primary" disabled={submission.busy}>
              {submission.busy ? pendingLabel : label}
            </button>
          </div>
        </form>
      </dialog>
    </>
  );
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

function LoginFrame({ children }: { children: ReactNode }) {
  return (
    <main className="login">
      <div className="login-frame">
        <div className="login-intro">
          <Brand />
          <div>
            <h1>From shortlist to Word report</h1>
            <p>
              Organize candidates by position, upload their CVs, and generate
              editable reports from your firm’s Word template.
            </p>
          </div>
        </div>
        <div className="login-panel">{children}</div>
      </div>
    </main>
  );
}

function SignIn({ onSignIn }: { onSignIn: (value: Session) => void }) {
  const [error, setError] = useState("");
  const [invalid, setInvalid] = useState<"username" | "password">();
  const submission = useSubmit();

  function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const missing = !data.get("username")
      ? "username"
      : !data.get("password")
        ? "password"
        : undefined;
    setInvalid(missing);
    if (missing) {
      setError(
        missing === "username" ? "Enter your username." : "Enter your password."
      );
      const field = form.elements.namedItem(missing);
      if (field instanceof HTMLInputElement) field.focus();
      return;
    }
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
    <LoginFrame>
      <h2>Sign in</h2>
      <p className="muted">Sign in to your Fabrikam workspace.</p>
      <form
        onSubmit={signIn}
        className="form-stack"
        noValidate
        onChange={() => {
          setError("");
          setInvalid(undefined);
        }}
      >
        <label>
          Username
          <input
            name="username"
            autoComplete="username"
            spellCheck={false}
            required
            aria-invalid={invalid === "username" || undefined}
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
            aria-invalid={invalid === "password" || undefined}
            disabled={submission.busy}
          />
        </label>
        <ErrorMessage>{error}</ErrorMessage>
        <button className="primary" disabled={submission.busy}>
          {submission.busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </LoginFrame>
  );
}

const AccountContext = createContext<Session | null>(null);

export function useAccount() {
  const account = useContext(AccountContext);
  if (!account) throw new Error("An authenticated portal session is required.");
  return account;
}

export function PortalShell({
  entra,
  children,
}: {
  entra: boolean;
  children: ReactNode;
}) {
  const page = workspacePage(usePathname());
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

  if (account === undefined && error) {
    return (
      <LoginFrame>
        <ErrorMessage>{error}</ErrorMessage>
        {entra && <a href="/.auth/logout">Sign out of Microsoft</a>}
        <button
          onClick={() => {
            setError("");
            setLoad(load + 1);
          }}
        >
          Try again
        </button>
      </LoginFrame>
    );
  }

  if (account === null && entra)
    return (
      <LoginFrame>
        <h2>Sign in</h2>
        <a className="button primary" href="/.auth/login/aad">
          Sign in with Microsoft
        </a>
      </LoginFrame>
    );
  if (account === null) return <SignIn onSignIn={setAccount} />;

  return (
    <div className="workspace">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <aside className="sidebar">
        <Brand />
        {account ? (
          <>
            <nav aria-label="Workspace">
              <Link
                href="/"
                aria-current={page !== "templates" ? "page" : undefined}
              >
                <Icon name="positions" /> Positions
              </Link>
              {account.role === "Manager" && (
                <Link
                  href="/templates"
                  aria-current={page === "templates" ? "page" : undefined}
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
                <Icon name="logout" />{" "}
                {signOut.busy ? "Signing out…" : "Sign out"}
              </button>
            </div>
          </>
        ) : (
          <>
            <nav className="sidebar-skeleton" aria-hidden="true">
              <span className="skeleton skeleton-button" />
              <span className="skeleton skeleton-button" />
            </nav>
            <div className="account sidebar-skeleton" aria-hidden="true">
              <div className="account-name">
                <span className="skeleton skeleton-line-short" />
                <span className="skeleton skeleton-line-short" />
              </div>
              <span className="skeleton skeleton-button" />
            </div>
          </>
        )}
      </aside>
      <main className="content" id="main-content" tabIndex={-1}>
        <ErrorMessage>{error}</ErrorMessage>
        {account ? (
          <AccountContext.Provider value={account}>
            <ToastProvider>{children}</ToastProvider>
          </AccountContext.Provider>
        ) : (
          <PageSkeleton page={page} />
        )}
      </main>
    </div>
  );
}
