"use client";

import { useEffect, useId, useRef, useState, type CSSProperties } from "react";
import { message, mutate, PortalError } from "../../lib/api";
import {
  documentPages,
  type DocumentPages,
  type FieldChange,
} from "../../lib/contract";

export type DocumentLocation = { id: string; label: string; reveal?: boolean };
export type PendingDocumentChange =
  | { mode: "field"; change: FieldChange }
  | { mode: "location"; field_id: string; choice_id: string };

export function DocumentView({
  path,
  filename,
  revision,
  location,
  pending,
  reload,
}: {
  path: string;
  filename: string;
  revision: number;
  location?: DocumentLocation;
  pending?: PendingDocumentChange;
  reload: () => void;
}) {
  const viewerId = useId();
  const aside = useRef<HTMLElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const target = useRef<HTMLSpanElement>(null);
  const [attempt, setAttempt] = useState(0);
  const [expanded, setExpanded] = useState(true);
  const [original, setOriginal] = useState(false);
  const [zoom, setZoom] = useState(false);
  const [pageIndex, setPageIndex] = useState(0);
  const [shown, setShown] = useState<{ key: string; pages: DocumentPages }>();
  const [failed, setFailed] = useState<{
    key: string;
    message: string;
    stale: boolean;
  }>();
  const mode = original ? "original" : (pending?.mode ?? "draft");
  const body = JSON.stringify({
    expected_revision: revision,
    ...(original || !pending ? { mode } : pending),
  });
  const requestKey = JSON.stringify([path, body, attempt]);
  const current = shown?.key === requestKey;
  const failure = failed?.key === requestKey ? failed : undefined;
  const error = failure?.message;
  const loading = !current && !error;
  const selected = location && shown?.pages.locations[location.id];
  const page = shown?.pages.pages[pageIndex];
  const sheet: (CSSProperties & { "--page-aspect": number }) | undefined =
    page && {
      "--page-aspect": page.width / page.height,
      width: zoom ? (page.width * 4) / 3 : undefined,
    };

  useEffect(() => {
    if (location?.reveal) {
      setExpanded(true);
      aside.current?.scrollIntoView({ block: "nearest" });
    }
  }, [location]);

  useEffect(() => {
    if (!expanded) return;
    const controller = new AbortController();
    async function load() {
      for (let retry = 0; !controller.signal.aborted; retry++) {
        try {
          const payload: object = JSON.parse(body);
          const pages = await mutate(
            path + "/document-view",
            documentPages,
            { method: "POST", body: payload },
            controller.signal
          );
          if (!controller.signal.aborted) {
            setShown({ key: requestKey, pages });
            setPageIndex((index) => Math.min(index, pages.pages.length - 1));
          }
          return;
        } catch (failure) {
          if (controller.signal.aborted) return;
          if (
            failure instanceof PortalError &&
            failure.status === 503 &&
            retry < 5
          ) {
            await new Promise((resolve) =>
              window.setTimeout(resolve, 300 * (retry + 1))
            );
            continue;
          }
          setFailed({
            key: requestKey,
            message: message(failure),
            stale:
              failure instanceof PortalError &&
              failure.code === "template_proposal_changed",
          });
          return;
        }
      }
    }
    if (current) return;
    const timer = window.setTimeout(
      () => void load(),
      mode === "field" || mode === "location" ? 250 : 0
    );
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [attempt, body, current, expanded, mode, path, requestKey]);

  useEffect(() => {
    if (expanded && selected) setPageIndex(selected.page);
  }, [expanded, location, selected]);
  useEffect(() => {
    if (
      expanded &&
      selected &&
      pageIndex === selected.page &&
      scroll.current &&
      target.current
    )
      scroll.current.scrollTop =
        target.current.offsetTop - scroll.current.clientHeight / 3;
  }, [expanded, location, pageIndex, selected, zoom]);

  const viewLabel =
    mode === "original"
      ? "Original template"
      : pending
        ? "Unsaved changes"
        : "Saved draft";

  return (
    <aside ref={aside} className="document-view" aria-label="Word document">
      <div className="document-view-heading">
        <div>
          <h4>Word document</h4>
          <span>{filename}</span>
        </div>
        <button
          type="button"
          aria-controls={viewerId}
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? "Hide" : "Show"}
        </button>
      </div>
      <div id={viewerId} hidden={!expanded}>
        <div className="document-toolbar">
          <div role="group" aria-label="Word view">
            <button
              type="button"
              aria-pressed={!original}
              onClick={() => setOriginal(false)}
            >
              {pending ? "Unsaved changes" : "Saved draft"}
            </button>
            <button
              type="button"
              aria-pressed={original}
              onClick={() => setOriginal(true)}
            >
              Original
            </button>
          </div>
          {page && (
            <button
              type="button"
              aria-pressed={zoom}
              onClick={() => setZoom(!zoom)}
            >
              {zoom ? "Fit page" : "Zoom in"}
            </button>
          )}
        </div>
        <p className="document-caption" role="status">
          {loading
            ? page
              ? "Updating Word pages…"
              : "Loading Word pages…"
            : error
              ? error + (page ? " Showing the previous preview." : "")
              : `${viewLabel}${original ? "" : " with illustrative values"}.`}
        </p>
        {error && (
          <div className="document-retry">
            {failure?.stale ? (
              <button type="button" onClick={reload}>
                Reload Word draft
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setAttempt((value) => value + 1)}
              >
                Retry document view
              </button>
            )}
          </div>
        )}
        <div
          className="document-sheet-scroll"
          ref={scroll}
          tabIndex={page ? 0 : undefined}
          role="region"
          aria-label="Word page"
          aria-busy={loading}
        >
          {page && (
            <div className="document-sheet" style={sheet}>
              {/* eslint-disable-next-line @next/next/no-img-element -- local page raster, already sized */}
              <img
                src={`data:image/jpeg;base64,${page.image}`}
                width={page.width}
                height={page.height}
                alt=""
              />
              <p className="sr-only">{page.text}</p>
              {selected?.page === pageIndex && (
                <span
                  ref={target}
                  className="document-marker"
                  data-active=""
                  style={{ top: `${100 * selected.top}%` }}
                  aria-hidden="true"
                />
              )}
            </div>
          )}
        </div>
        {shown && (
          <div
            className="document-navigation"
            role="group"
            aria-label="Word pages"
          >
            <button
              type="button"
              disabled={pageIndex === 0}
              onClick={() => {
                setPageIndex(pageIndex - 1);
                scroll.current?.scrollTo(0, 0);
              }}
            >
              Previous
            </button>
            <span aria-live="polite">
              Page {pageIndex + 1} of {shown.pages.pages.length}
            </span>
            <button
              type="button"
              disabled={pageIndex + 1 >= shown.pages.pages.length}
              onClick={() => {
                setPageIndex(pageIndex + 1);
                scroll.current?.scrollTo(0, 0);
              }}
            >
              Next
            </button>
          </div>
        )}
        {current && location && (
          <p className="document-caption" role="status">
            {selected
              ? `${location.label} on page ${selected.page + 1}`
              : `No visible Word location for ${location.label}.`}
          </p>
        )}
      </div>
    </aside>
  );
}
