"use client";

import Link from "next/link";
import { DateLabel, Icon } from "../../lib/ui";
import { useTemplates, versionReviewHref } from "./workspace";

export default function ActiveTemplatePage() {
  const { library } = useTemplates();
  const active = library.versions.find((item) => item.is_active);

  return (
    <section aria-labelledby="active-template-title">
      <div className="panel-heading">
        <h2 id="active-template-title">Active template</h2>
        <p className="muted">Used for new reports across all positions.</p>
      </div>
      <div className="surface active-template">
        <Icon name="templates" className="document-icon" />
        <div>
          <h3>{active?.filename ?? "No active template"}</h3>
          {active ? (
            <p className="muted">
              Confirmed <DateLabel value={active.confirmed_at} withTime />
            </p>
          ) : (
            <p className="muted">
              {library.versions.length
                ? "Choose a confirmed version to start generating reports."
                : "Upload a Word template to start reviewing its field mapping."}
            </p>
          )}
        </div>
        {active ? (
          <Link
            className="button"
            href={versionReviewHref(active.template_version_id)}
          >
            Review active template
          </Link>
        ) : library.versions.length ? (
          <Link className="button primary" href="/templates/history">
            Open version history
          </Link>
        ) : (
          <Link
            className="button primary"
            href="/templates/drafts#new-template"
          >
            Upload template
          </Link>
        )}
      </div>
    </section>
  );
}
