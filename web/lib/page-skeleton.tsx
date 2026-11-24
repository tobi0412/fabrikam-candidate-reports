const loadingLabels = {
  positions: "Loading positions…",
  position: "Loading position…",
  templates: "Loading templates…",
};

type WorkspacePage = keyof typeof loadingLabels;

export function workspacePage(pathname: string): WorkspacePage {
  if (pathname.startsWith("/positions/")) return "position";
  if (pathname === "/templates" || pathname === "/templates/")
    return "templates";
  return "positions";
}

function SkeletonRows() {
  return (
    <div className="skeleton-rows">
      {[1, 2, 3].map((row) => (
        <div key={row}>
          <span className="skeleton skeleton-line" />
          <span className="skeleton skeleton-line-short" />
          <span className="skeleton skeleton-line-short" />
        </div>
      ))}
    </div>
  );
}

export function PageSkeleton({ page }: { page: WorkspacePage }) {
  return (
    <div className="page-skeleton" role="status">
      <span className="sr-only">{loadingLabels[page]}</span>
      <div className="skeleton-layout" aria-hidden="true">
        <div className="page-heading">
          <div className="skeleton-heading">
            <span className="skeleton skeleton-title" />
            <span className="skeleton skeleton-description" />
          </div>
          {page === "positions" && (
            <span className="skeleton skeleton-button" />
          )}
        </div>
        <ul className="workflow">
          {[1, 2, 3].map((step) => (
            <li key={step}>
              <div>
                <span className="skeleton skeleton-icon" />
                <div className="step-text">
                  <span className="skeleton skeleton-line-short" />
                  <span className="skeleton skeleton-line" />
                </div>
              </div>
            </li>
          ))}
        </ul>
        {page === "templates" ? (
          <>
            <div className="active-template">
              <span className="skeleton skeleton-icon" />
              <div>
                <span className="skeleton skeleton-line-short" />
                <span className="skeleton skeleton-line" />
              </div>
            </div>
            <div className="template-workspace">
              <div className="surface template-upload">
                <span className="skeleton skeleton-line-short" />
                <span className="skeleton skeleton-button" />
                <span className="skeleton skeleton-button" />
              </div>
              <div className="proposal-list">
                <span className="skeleton skeleton-line" />
                <div className="surface table-shell">
                  <SkeletonRows />
                </div>
              </div>
              <div className="surface history">
                <span className="skeleton skeleton-line-short" />
                <span className="skeleton skeleton-line" />
              </div>
            </div>
          </>
        ) : (
          <>
            {page === "position" && (
              <div className="surface">
                <span className="skeleton skeleton-line" />
                <div className="drop-zone">
                  <span className="skeleton skeleton-icon" />
                  <span className="skeleton skeleton-line" />
                  <span className="skeleton skeleton-line-short" />
                </div>
              </div>
            )}
            <div className="surface table-shell">
              <div className="section-toolbar">
                <span className="skeleton skeleton-line" />
                {page === "positions" && (
                  <span className="skeleton skeleton-button" />
                )}
              </div>
              <SkeletonRows />
            </div>
          </>
        )}
      </div>
    </div>
  );
}
