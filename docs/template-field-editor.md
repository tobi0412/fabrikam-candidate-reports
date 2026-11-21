# Edit fields in a saved Word template

Give a Manager control over the fields in a mapping draft. Build on the existing Templates review, revision checks, Word validator and preview. The first release uses the sections already present in the mapping. Creating sections or changing their Word row and paragraph boundaries is a separate follow-up.

## Manager workflow

- **Add field** starts from an eligible Word location in the saved document. Show its nearby label, the field name, what to extract, its source (CV, Position job title or hiring company), and **Belongs to section**. Offer “Once per candidate” and the existing named repeat sections with their nesting visible.
- **Edit field** lets the Manager change those details while keeping its internal ID stable. For a wrong-section blocker, offer locations in the intended destination section even if the current section has zero choices. Save the section and location together. Explain when no eligible location exists.
- **Remove field** shows exactly what will appear at that location in the finished report. Preserve authored wording and formatting. Never silently release a required candidate-name or source-bound sample safeguard. Explain how to resolve a blocked removal.
- Save edits to a revisioned draft and refresh its blockers. To edit a confirmed or active version, create a separate draft from its saved source and mapping. Confirmation and activation stay explicit. Queued jobs keep their version snapshot. Field edits and previews make zero model calls.

## Interface

Use the supplied `frontend-design` skill. Design for a recruiting Manager comparing a Word label with its meaning and repeat section. Keep the field and its Word context visible together, reuse the portal typography and controls, and show exactly where a moved field landed. Before coding, compare two compact layouts against the existing page. Review the rendered editor at desktop and phone widths, including keyboard focus, error recovery and removal confirmation.

## Verification

- Reproduce a field assigned to the wrong section with zero eligible locations there. Move it to its valid section, reload and download a preview with two distinctly named sample jobs. Reopen the DOCX and verify the candidate appears once, each job appears in its intended place, and styles, table structure and authored Comments survive.
- Exercise add, rename, change source and remove through the API and browser. Verify the edited mapping drives subsequent extraction and rendering, stale revisions conflict, Consultants cannot edit, and protected or forged locations fail validation. Cover an active version and a previously queued job.
- Align OpenAPI, frontend types and decision notes. Run backend tests on isolated PostgreSQL with Azure stubbed, frontend typecheck, production build and browser workflows. Use synthetic screenshots and documents for evidence.
