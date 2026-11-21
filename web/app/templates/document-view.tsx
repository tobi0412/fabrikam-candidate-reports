"use client";

import { useEffect, useId, useRef, useState } from "react";

export type DocumentLocation = {
  id: string;
  label: string;
  reveal?: boolean;
};

export function DocumentView({
  path,
  filename,
  location,
}: {
  path: string;
  filename: string;
  location?: DocumentLocation;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const viewerId = useId();
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  const [found, setFound] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [expanded, setExpanded] = useState(true);

  useEffect(() => {
    if (location?.reveal) {
      setExpanded(true);
      frame.current?.parentElement
        ?.closest("aside")
        ?.scrollIntoView({ block: "nearest" });
    }
  }, [location]);

  useEffect(() => {
    const doc = frame.current?.contentDocument;
    if (!doc || !loaded || !expanded) return;
    doc.querySelector("[data-active]")?.removeAttribute("data-active");
    const node = location && doc.getElementById(location.id);
    const paragraph = node?.closest<HTMLElement>("p,h1,h2,h3,h4,h5,h6");
    setFound(!!paragraph);
    if (paragraph) {
      paragraph.setAttribute("data-active", "");
      const win = doc.defaultView;
      if (win)
        win.scrollTo(
          0,
          win.scrollY +
            paragraph.getBoundingClientRect().top -
            win.innerHeight / 3
        );
    }
  }, [location, loaded, expanded]);

  return (
    <aside className="document-view" aria-label="Saved Word document">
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
        {failed && (
          <div className="document-retry">
            <p>The document view could not be loaded.</p>
            <button
              type="button"
              onClick={() => {
                setFailed(false);
                setLoaded(false);
                setAttempt((value) => value + 1);
              }}
            >
              Retry document view
            </button>
          </div>
        )}
        <iframe
          key={attempt}
          ref={frame}
          sandbox="allow-same-origin"
          loading="lazy"
          hidden={failed}
          title={`Word document: ${filename}`}
          src={`/api/v1${path}/document-view`}
          onLoad={() => {
            const available = !!frame.current?.contentDocument?.querySelector(
              "[data-template-document]"
            );
            setLoaded(available);
            setFailed(!available);
          }}
        />
        <p className="document-caption">
          {loaded && location
            ? found
              ? `Highlighted paragraph · ${location.label}`
              : `No mapped paragraph for ${location.label}.`
            : "Text and tables from the saved template. Open the Word download for the final layout."}
        </p>
      </div>
    </aside>
  );
}
