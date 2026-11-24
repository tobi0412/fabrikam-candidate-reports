"use client";

import Link from "next/link";
import { useRef } from "react";
import { DateLabel, Icon } from "../../../../lib/ui";
import { ProposalReview } from "../../proposal-review";
import { useTemplates } from "../../workspace";

export function VersionReview({ id }: { id: string }) {
  const { library, refresh, activating, activate } = useTemplates();
  const heading = useRef<HTMLHeadingElement>(null);
  const saved = library.versions.find(
    ({ template_version_id }) => template_version_id === id
  );
  const review =
    saved &&
    library.proposals.find(
      ({ proposal_id }) => proposal_id === saved.proposal_id
    );

  return (
    <section className="version-review" aria-labelledby="version-review-title">
      <Link className="back-link" href="/templates/history">
        <Icon name="back" /> Back to version history
      </Link>
      <header className="title-row version-review-heading">
        <div>
          <h2 ref={heading} tabIndex={-1} id="version-review-title">
            {saved ? "Review confirmed version" : "Version unavailable"}
          </h2>
          {saved && (
            <p className="muted">
              Confirmed <DateLabel value={saved.confirmed_at} withTime />
            </p>
          )}
        </div>
        {saved &&
          (saved.is_active ? (
            <span className="status succeeded">Active</span>
          ) : (
            <button
              type="button"
              className="primary"
              disabled={activating}
              onClick={() => {
                heading.current?.focus();
                activate(saved);
              }}
            >
              Activate
            </button>
          ))}
      </header>
      {review?.review_state === "confirmed" && review.mapping ? (
        <ProposalReview review={review} refresh={refresh} />
      ) : (
        <p className="surface empty">
          {saved
            ? `The saved Word mapping for ${saved.filename} is unavailable.`
            : "Choose another confirmed version from Version history."}
        </p>
      )}
    </section>
  );
}
