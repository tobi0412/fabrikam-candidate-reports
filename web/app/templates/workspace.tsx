"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { message, mutate, read } from "../../lib/api";
import {
  templateList,
  version,
  type TemplateList,
  type TemplateVersion,
} from "../../lib/contract";
import { useToast } from "../../lib/toast";
import { ErrorMessage, isPending, usePolling } from "../../lib/ui";
import { useSubmit } from "../../lib/use-submit";

const sections = [
  { href: "/templates", label: "Active" },
  { href: "/templates/history", label: "Version history" },
  { href: "/templates/drafts", label: "Drafts" },
];

export function versionReviewHref(id: string) {
  return "/templates/history/" + encodeURIComponent(id);
}

const TemplatesContext = createContext<{
  library: TemplateList;
  refresh: (signal?: AbortSignal) => Promise<boolean>;
  setLibrary: (update: (library: TemplateList) => TemplateList) => void;
  activating: boolean;
  activate: (item: TemplateVersion) => void;
} | null>(null);

export function useTemplates() {
  const workspace = useContext(TemplatesContext);
  if (!workspace) throw new Error("Templates workspace is required.");
  return workspace;
}

export function TemplatesWorkspace({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [library, setLibrary] = useState<TemplateList>();
  const [loadError, setLoadError] = useState("");
  const [activationError, setActivationError] = useState("");
  const sequence = useRef(0);
  const activation = useSubmit();
  const showToast = useToast();

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const request = ++sequence.current;
    try {
      const current = await read("/templates", templateList, signal);
      if (request === sequence.current && !signal?.aborted) {
        setLibrary(current);
        setLoadError("");
      }
      return true;
    } catch (failure) {
      if (request === sequence.current && !signal?.aborted) {
        setLoadError(message(failure));
      }
      return false;
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [pathname, refresh]);

  usePolling(
    pathname === "/templates/drafts" &&
      (library?.proposals.some(({ analysis_state }) =>
        isPending(analysis_state)
      ) ??
        false),
    async (signal) => {
      await refresh(signal);
    }
  );

  function activate(item: TemplateVersion) {
    void activation.run(async () => {
      setActivationError("");
      try {
        const active = await mutate(
          `/templates/${encodeURIComponent(item.template_version_id)}/activate`,
          version,
          { method: "POST" }
        );
        setLibrary(
          (current) =>
            current && {
              ...current,
              active_version_id: active.template_version_id,
              versions: current.versions.map((saved) => ({
                ...saved,
                is_active:
                  saved.template_version_id === active.template_version_id,
              })),
            }
        );
        showToast("Template activated.");
        await refresh();
      } catch (failure) {
        setActivationError(message(failure));
      }
    });
  }

  return (
    <>
      <header className="page-heading">
        <h1>Templates</h1>
      </header>
      <nav className="template-nav" aria-label="Templates">
        {sections.map(({ href, label }) => {
          const current = pathname === href;
          const selected =
            current ||
            (pathname.startsWith(href + "/") && href !== "/templates");
          return (
            <Link
              key={href}
              href={href}
              aria-current={
                current ? "page" : selected ? "location" : undefined
              }
              onNavigate={() => setActivationError("")}
            >
              {label}
            </Link>
          );
        })}
      </nav>
      <ErrorMessage>{loadError || activationError}</ErrorMessage>
      {activation.busy && <p role="status">Activating template…</p>}
      {library ? (
        <TemplatesContext.Provider
          value={{
            library,
            refresh,
            setLibrary: (update) =>
              setLibrary((current) => current && update(current)),
            activating: activation.busy,
            activate,
          }}
        >
          {children}
        </TemplatesContext.Provider>
      ) : loadError ? (
        <button type="button" onClick={() => void refresh()}>
          Reload templates
        </button>
      ) : (
        <div className="surface template-loading" role="status">
          <span className="sr-only">Loading templates…</span>
          <span className="skeleton skeleton-line-short" aria-hidden="true" />
          <span className="skeleton skeleton-line" aria-hidden="true" />
        </div>
      )}
    </>
  );
}
