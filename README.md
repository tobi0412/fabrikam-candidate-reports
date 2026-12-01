# Fabrikam Candidate Reports

A recruiting portal that turns candidate PDFs into editable Word reports. Consultants upload CVs in batches, track each report, and finish their assessments in Word. Managers can review and activate revised Word templates, including templates that introduce new fields without a code release.

I built this project as a technical assessment using Next.js, FastAPI, and PostgreSQL. The worker supports OpenAI and Azure OpenAI. The repository includes deployment configuration for Azure Container Apps.

## How it works

```mermaid
flowchart LR
    Manager["Manager reviews a Word template"] --> Mapping["Approved field mapping"]
    Consultant["Consultant uploads candidate PDFs"] --> Queue["PostgreSQL job queue"]
    Mapping --> Queue
    Queue --> Extract["Worker extracts CV fields with source evidence"]
    Extract --> Render["Renderer fills a copy of the template"]
    Render --> Report["Editable Word report"]
```

- **Reviewable Word templates.** The worker uses the configured model to propose a field mapping. A Manager resolves ambiguous locations in a Word preview before confirming a version. The renderer applies the approved mapping to the original document structure, preserving layout, styles, and consultant prompts. [Template review workspace](docs/template-review-workspace.md) · [Word renderer](backend/fabrikam/docx/render.py)
- **Evidence-backed extraction.** The worker locates the CV within a PDF before extracting its fields. It checks source citations and uses page images when PDF text is insufficient. Cover letters and unrelated documents cannot generate a report on their own. [Extraction pipeline](backend/fabrikam/extraction/two_stage.py)
- **Durable report generation.** Each job pins the CV revision, template version, and position details. Retries use those same inputs, and the last successful report stays available while a replacement runs. The worker shares a token budget across template analysis and extraction and backs off on HTTP 429 responses. [Job queue](backend/fabrikam/worker/queue.py)
- **Role-based access.** FastAPI uses database-backed sessions and checks Consultant and Manager permissions on protected routes. PostgreSQL stores uploads, jobs, and reports. The Azure deployment runs the worker separately and keeps its model credentials on the server. [API contracts](docs/contracts.md#roles-and-route-matrix) · [Deployment runbook](docs/release.md)

### CV processing limits

The upload limit is 10 pages and 15 MiB per CV PDF. The worker budgets 9,000 tokens per rolling minute, based on the original Azure OpenAI deployment's 10,000-token quota. A dense PDF can exceed the per-request token budget even within the page limit.

## Try it locally

Run the Word rendering and CV extraction tests with Python 3.12 and uv. These tests use synthetic fixtures and stub model responses.

```sh
uv run pytest -q tests/test_docx_engine.py tests/test_extraction.py
```

[Sample CV PDFs](evals/fixtures/synthetic-pdfs/) · [Synthetic Word fixtures](docs/contracts.md#word-templates)

### Start with Docker Compose

Start Docker and run these steps from the repository root.

1. Copy `.env.example` to `.env` if you do not already have a local configuration. Set `LOCAL_DB_PASSWORD`. The example includes local accounts for both roles.
2. Run `docker compose up --build -d web` and open the [local portal](http://localhost:3000).
3. To analyze templates and generate reports, configure a [model provider](docs/local-development.md#model-provider) in `.env`. Run `docker compose up -d worker`.
4. Generate a sample template with `uv run python -m evals.run_templates --generate --case basic`. Sign in as a Manager to upload, review, confirm, and activate `evals/fixtures/synthetic-templates/basic.docx`.
5. Sign in as a Consultant, create a position, and upload a [sample CV](evals/fixtures/synthetic-pdfs/cv-leona-mercer.pdf). Download the Word report when the job succeeds.

Run `docker compose down` to stop the stack and retain local data. [Native development guide](docs/local-development.md)

## Evaluation

In a live Word evaluation, one mixed-layout template passed with zero records and failed with one or three. The checks reopened the generated DOCX files and compared values, formatting, and repeated sections. [Word layout evaluation](evals/README.md#word-layout-generalization)

### Live Azure extraction evaluation

In one recorded run on 10 synthetic PDFs, the two-stage extractor classified all 10 correctly. Five passed every field and citation check. The scanned CV still missed four citation checks in a focused rerun. [CV extraction evaluation](evals/README.md#cv-extraction)

## Project references

- [Product specification](SPEC.md) covers the reporting workflow and acceptance criteria.
- [Implementation guide](docs/implementation.md) describes the components and their interfaces.
- [Decision log](DECISIONS.md) records the design choices, tradeoffs, and evaluation results.
