# Edit fields in a saved Word template

Give a Manager control over the fields in a mapping draft. Build on the existing Templates review, revision checks, Word validator and preview. The first release uses the sections already present in the mapping. Creating sections or changing their Word row and paragraph boundaries is a separate follow-up.

## Manager workflow

- **Add field** starts from an eligible Word location in the saved document. Show its nearby label, the field name, what to extract, its source (CV, Position job title or hiring company), and **Belongs to section**. Offer “Once in the report” and the existing named repeat sections with their nesting visible.
- **Edit field** lets the Manager change those details while keeping its internal ID stable. For a wrong-section blocker, offer locations in the intended destination section even if the current section has zero choices. Save the section and location together. Explain when no eligible location exists.
- **Remove field** shows exactly what will appear at that location in the finished report. Preserve authored wording and formatting. Never silently release a required candidate-name or source-bound sample safeguard. Explain how to resolve a blocked removal.
- Save edits to a revisioned draft and refresh its blockers. To edit a confirmed or active version, create a separate draft from its saved source and mapping. Confirmation and activation stay explicit. Queued jobs keep their version snapshot. Field edits and previews make zero model calls.

## Interface

Use the supplied `frontend-design` skill. Design for a recruiting Manager comparing a Word label with its meaning and repeat section. Keep the field and its Word context visible together, reuse the portal typography and controls, and show exactly where a moved field landed. Before coding, compare two compact layouts against the existing page. Review the rendered editor at desktop and phone widths, including keyboard focus, error recovery and removal confirmation.

The Word mapping is a section outline. Use the **+** beside a section to add a field there, the pencil to edit a field, and **×** to review its removal. Drag a field by its grip to move it between sections. Selecting the grip opens the same move action for keyboard and touch users. A drop saves immediately when the destination offers one eligible location. Multiple locations open a picker, and an unavailable location leaves the saved draft intact.

The left-hand document view displays the saved template’s headings, text, and tables even while the mapping has blockers. **Show in document** highlights the paragraph associated with a field issue. The field editor follows the selected Word location. The generated DOCX download shows the final formatting and pagination.

## Verification

- Reproduce a field assigned to the wrong section with zero eligible locations there. Move it to its valid section, reload and download a preview with two distinctly named sample jobs. Reopen the DOCX and verify the candidate appears once, each job appears in its intended place, and styles, table structure and authored Comments survive.
- Exercise add, rename, change source and remove through the API and browser. Verify the edited mapping drives subsequent extraction and rendering, stale revisions conflict, Consultants cannot edit, and protected or forged locations fail validation. Cover an active version and a previously queued job.
- Align OpenAPI, frontend types and decision notes. Run backend tests on isolated PostgreSQL with Azure stubbed, frontend typecheck, production build and browser workflows. Use synthetic screenshots and documents for evidence.

## API and removal rules

- `POST /templates/{id}/field-editor` takes `expected_revision` and an optional `field_id`. It returns named sections, their available locations and Word excerpts, the current selection, and the removal result or reason. Section paths reflect the repeat hierarchy. An empty location list leaves the section selector available.
- `PATCH /templates/{id}/fields` takes `expected_revision` and `change` with kind `add`, `edit` or `remove`. Add and edit select an opaque choice ID in the destination section. The existing location-only correction route stays available.
- `POST /templates/{id}/draft` takes the version ID with an empty body and returns a separate reviewable proposal. Create a draft in **Version history** to edit a confirmed or active version.
- Removal clears explicit markers, keeps insertion anchors blank and restores optional authored samples. It preserves the surrounding runs and styles. Candidate-name and source-bound fields show why removal is unavailable.

The synthetic browser workflow runs against the production Next.js build and the real API. Start a fresh isolated database, then run the following from the repository root. The fixture seeds a Manager login and a review created before the field editor existed. It makes no Azure requests.

```sh
DATABASE_URL="$FIELD_EDITOR_BROWSER_DATABASE" uv run python -m tests.fixtures.field_editor
DATABASE_URL="$FIELD_EDITOR_BROWSER_DATABASE" PORTAL_AUTH_MODE=local \
  PORTAL_ORIGIN=http://127.0.0.1:3107 PORTAL_SECURE_COOKIE=0 \
  uv run uvicorn fabrikam.api.app:app --host 127.0.0.1 --port 58038
```

Run the browser suite in a second terminal. Playwright writes the synthetic screenshots and downloaded DOCX files to `web/test-results/`.

```sh
cd web
FIELD_EDITOR_E2E=1 API_UPSTREAM=http://127.0.0.1:58038 \
  PLAYWRIGHT_CHANNEL=chrome npm test -- --workers=1
```
