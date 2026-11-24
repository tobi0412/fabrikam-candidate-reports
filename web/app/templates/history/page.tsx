"use client";

import Link from "next/link";
import { useRef } from "react";
import { DateLabel, Icon } from "../../../lib/ui";
import { useTemplates, versionReviewHref } from "../workspace";

export default function TemplateHistoryPage() {
  const { library, activating, activate } = useTemplates();
  const heading = useRef<HTMLHeadingElement>(null);

  return (
    <section className="version-history" aria-labelledby="version-history">
      <div className="panel-heading">
        <h2 id="version-history" tabIndex={-1} ref={heading}>
          Version history
        </h2>
        <p className="muted">
          Activation applies to newly queued reports across all positions.
        </p>
      </div>
      {library.versions.length ? (
        <ul className="surface versions" role="list">
          {library.versions.map((item) => {
            const label = `version-${item.template_version_id}`;
            return (
              <li key={item.template_version_id}>
                <div className="version-name">
                  <Icon name="templates" className="document-icon" />
                  <div id={label}>
                    <strong>{item.filename}</strong>
                    <small>
                      Confirmed <DateLabel value={item.confirmed_at} withTime />
                    </small>
                  </div>
                </div>
                <div className="version-actions">
                  {item.is_active && (
                    <span className="status succeeded">Active</span>
                  )}
                  <Link
                    className="button"
                    aria-describedby={label}
                    href={versionReviewHref(item.template_version_id)}
                  >
                    Review
                  </Link>
                  {!item.is_active && (
                    <button
                      type="button"
                      className="primary"
                      disabled={activating}
                      aria-describedby={label}
                      onClick={() => {
                        heading.current?.focus();
                        activate(item);
                      }}
                    >
                      Activate
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        <div className="surface empty">
          <p>Confirm a draft to add your first version.</p>
          <Link href="/templates/drafts">Open drafts</Link>
        </div>
      )}
    </section>
  );
}
