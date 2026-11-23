# Pipeline evaluations

## CV extraction

The live suite scores classification, mapped fields, and supporting citations across nine synthetic documents. Each case uses a fixed Word template mapping and a PDF generated in memory. The expected results and checks live in [cases.py](cases.py). The Azure entry point is [run_live.py](run_live.py).

### Run the suite

Run from the repository root. List the cases offline with:

```sh
uv run python -m evals.run_live --list
```

Run all nine against the deployment configured in the local `.env`:

```sh
uv run --env-file .env python -m evals.run_live --live
```

Use `--case cv --case letter` to select cases. The default evaluates the production two-stage extractor. Use `--extractor refined-combined` to compare the combined extractor with the same scorecards. Run one live evaluation at a time while the application worker is idle if they share an Azure quota.

Each output row lists the case ID, check counts, failed check names and model-call counts. Exit code 0 means every check passed, 1 means a quality check failed, and 2 means an operational or configuration error occurred. An operational error can leave a case unscored.

### Live comparison

Each row is one completed run on the same nine synthetic documents and Azure deployment. A case passes when every check for it passes. Elapsed time includes waiting for quota.

| Extractor                                                        | Cases passed | Checks passed | Azure calls | Azure tokens | Elapsed |
| ---------------------------------------------------------------- | -----------: | ------------: | ----------: | -----------: | ------: |
| Original (`bd08997`)                                             |          6/9 |         59/63 |          11 |       20,184 |   604 s |
| Separate classification and extraction (`61685e0`)               |          6/9 |         51/63 |          14 |       14,245 |   306 s |
| Combined extraction with mapping and page references (`0b941bb`) |          9/9 |         63/63 |          11 |       24,840 |   603 s |
| Refined two-stage extraction (`156479e`)                         |          9/9 |         63/63 |          15 |       17,541 |   363 s |

The initial two-stage extractor rejected the standard CV. Both refined extractors passed all nine cases in the runs shown. In two additional focused runs of the combined extractor on the letter plus scanned CV, the scores were 6/7 and 7/7. The missed check was the candidate-name citation.

On a separate ten-document synthetic set, refined two-stage classified all ten correctly and passed five cases end to end. Refined combined classified nine correctly and passed six end to end. After prompt changes, only the previously failing cases were rerun. Two-stage passed four of five and combined passed three of four. Both still missed four citation checks on the scanned CV.

## Word template evaluations

Generate the five synthetic Word files and run the production template mapper against the local Azure deployment.

```sh
uv run python -m evals.run_templates --generate
uv run --env-file .env python -m evals.run_templates --live
```

The files are generated under `evals/fixtures/synthetic-templates/`. The case definitions include the expected Word targets and sources, employer and role block boundaries, and the Comments heading and prompt. A field scores only when its exact Word target, source, and repeat scope match. A case passes when every expected field and group is correct, the proposal has no extra fields or groups, the candidate name and Comments are correctly identified, and the production approval validator accepts the mapping. The blank-tab case expects an insertion after a tab.

The runner records Azure's finish reason and actual input and output usage, plus whether the response produced a review and passed approval. Repeat a case by passing its `--case` argument multiple times. Run one live suite at a time with the local worker idle when they share a quota.

For every selected nonbasic case, a passing mapping is rendered with deterministic synthetic extraction values. The checks reopen the DOCX and compare its content and relevant formatting with the fixture expectations, including table cells and header values, the blank-tab insertion, and separate employers with nested career entries. These checks add zero model calls. The template result records `render_input: fixture` and the case fails if rendering fails or the reopened document differs from the expectations.

When the basic case is selected, the runner also sends a synthetic CV through the production extractor and checks the rendered Word document. If the model's basic mapping fails, this downstream control uses a reference mapping and labels the result `reference` in the output. Use `--reference-report` to run only that control.

### Live baseline on 2026-11-21

Six scored trials used the compact location IDs and the 4,400-token template output allowance on one Azure deployment. All six responses finished with `stop`. Two trials reached review and neither passed the approval validator. Two preliminary trials of the basic and table cases also returned complete responses and failed mapping validation. The table reports the scored run.

| Template          | Mapping outcome          | Exact fields | Exact repeat groups | Azure output tokens |
| ----------------- | ------------------------ | -----------: | ------------------: | ------------------: |
| Basic             | Invalid mapping metadata |            — |                   — |                 517 |
| Table and header  | Invalid mapping metadata |            — |                   — |                 676 |
| Nested career     | Review blocked           |          1/6 |                 0/2 |                 539 |
| Blank tab         | Invalid mapping metadata |            — |                   — |                 534 |
| Dense, first run  | Invalid mapping metadata |            — |                   — |               3,067 |
| Dense, second run | Review blocked           |         0/31 |                 0/2 |               4,172 |

The second dense run proposed 62 fields and eight groups for 31 expected slots and two groups. Its review contained 20 overlap issues and 26 missing target issues. A local scan of the original Word paragraphs found all 47 explicit placeholders across the five files, including the split-run name. This supports supplying the model with already-resolved spans for explicit placeholders and using it to interpret their meaning and grouping. The blank-tab value still requires an insertion target.

The downstream control passed all eight checks with the reference mapping. The extractor classified the synthetic CV and returned evidence for the candidate name. The rendered report filled the candidate and Position fields, preserved the original formatting and fixed wording, and kept the Comments prompt. Azure used 1,787 input and 124 output tokens across the two downstream calls.

### Live run with locally resolved slots

The same six trials used the same generated templates and Azure deployment. Python resolved the explicit Word spans before the model call. Azure classified slots by ID and selected repeat boundaries. Python placed each field into the selected group and checked the resulting mapping.

| Template          | Mapping outcome                  | Exact fields | Exact repeat groups | Azure input tokens | Azure output tokens |
| ----------------- | -------------------------------- | -----------: | ------------------: | -----------------: | ------------------: |
| Basic             | Passed                           |          3/3 |                 0/0 |                745 |                  98 |
| Table and header  | Passed                           |          5/5 |                 0/0 |                794 |                 154 |
| Nested career     | Passed                           |          6/6 |                 2/2 |                822 |                 225 |
| Blank tab         | Review blocked by the blank slot |          2/3 |                 0/0 |                720 |                  69 |
| Dense, first run  | Passed                           |        31/31 |                 2/2 |              1,489 |                 882 |
| Dense, second run | Passed                           |        31/31 |                 2/2 |              1,489 |                 936 |

The mapper passed five of six trials. Azure used 6,059 input and 2,364 output tokens across the six mapping calls, down from 11,250 input and 9,505 output tokens in the baseline. The worker's estimated reservation fell from 6,379 to 1,924 tokens for the basic request and from 7,624 to 5,080 for the dense request.

The basic report passed all eight downstream checks using the live model's mapping. Azure used 1,784 input and 125 output tokens in the two CV calls.

### Follow-up with blank-slot insertion

A focused live rerun of the blank-tab case matched all three field targets, protected the Comments, and passed the approval validator. Azure used 758 input tokens and 102 output tokens. Regression tests cover inserting a value after a tab with the original tab stop and selecting an empty table cell from the Manager's offered targets.

The live results above predate the mixed-template and nested Comments fixes. Offline regression tests cover those two changes.

## Word layout generalization

The [frozen manifest](generalization-manifest.jsonl) records the split, generated DOCX hashes, expected outcomes, and the two cases selected for Azure. Commit `f9d92e2` froze the fixtures, scorer, and split. It uses the production code from `281c3b5`. Commit `d638300` froze the candidate before the first holdout run. The fixture author also implemented the change, so the holdout isolates evaluation feedback, while the written layout definitions were visible.

### Rerun

Select a revision in a separate checkout and run these commands from its repository root.

```sh
uv run python -m evals.run_generalization --manifest --split all | diff - evals/generalization-manifest.jsonl
uv run python -m evals.run_generalization --scripted --split all
uv run pytest -q tests/test_template_generalization.py
```

Use `--split development` or `--split holdout` for one split. The runner exits with 1 when any selected case fails, including the documented holdout failure. For the opt-in live comparison, use the same deployment at both revisions. Run one evaluation at a time if the deployment shares the app's quota.

```sh
uv run --env-file .env python -m evals.run_generalization --live --split all
```

Live mode selects the two cases marked for Azure in the manifest. It uses the existing sequential executor with a 9,000-token rolling reservation budget, bounded timeouts, and retries for HTTP 429. The score rows report counts and status codes. The runner uses synthetic Word sources and synthetic extraction results.

### Case results

A renderable case requires the exact candidate identity targets and field count, approval, and a passing DOCX at zero, one, and three records. Python reopens each production report and checks the exact candidate and referee values at their authored locations, the order and number of records, paragraph and table structure, formatting, and fixed content. An ambiguity case passes when its unresolved location blocks approval, the Manager can review it, and the known identity stays correctly linked. It has no expected report. The scorer rejects approved mappings that link the referee to the candidate or swap their locations, and rejects a report with the wrong record count.

| Split       | Layout                     | Scripted baseline | Scripted candidate | Azure baseline | Azure candidate |
| ----------- | -------------------------- | ----------------- | ------------------ | -------------- | --------------- |
| Development | Renamed profile            | Fail              | Pass               | Fail           | Pass            |
| Development | Unattributed name          | Fail              | Pass               |                |                 |
| Holdout     | Heading-free tables        | Fail              | Fail               |                |                 |
| Holdout     | Multilingual career ledger | Pass              | Pass               |                |                 |
| Holdout     | Mixed sample packet        | Fail              | Pass               | Fail           | Fail            |
| Holdout     | Unattributed table name    | Fail              | Pass               |                |                 |

| Comparison           | Baseline cases | Candidate cases | Baseline DOCX files reopened | Candidate DOCX files reopened | Model calls per revision |
| -------------------- | -------------: | --------------: | ---------------------------: | ----------------------------: | -----------------------: |
| Scripted development |            0/2 |             2/2 |                          3/3 |                           3/3 |               2 scripted |
| Scripted holdout     |            1/4 |             3/4 |                          6/9 |                           6/9 |               4 scripted |
| Scripted total       |            1/6 |             5/6 |                         9/12 |                          9/12 |               6 scripted |
| Azure comparison     |            0/2 |             1/2 |                          6/6 |                           6/6 |                   2 live |

All four scored Azure calls returned HTTP 200 with finish reason `stop`. The baseline consumed 2,086 input and 379 output tokens. The candidate consumed 2,694 input and 586 output tokens. Three additional Azure calls on the development layout informed prompt work before the candidate freeze. The comparison made zero CV extraction calls.

The scripted results measure how production analysis and rendering handle declarations supplied for each layout. The executor supplies authored subject and repeat intent in the protocol supported by each revision. Azure makes those decisions itself during live runs. Because the render fixtures provide known values for Word locations, neither comparison measures whether CV extraction correctly distinguishes a referee from the candidate. Two live cases also leave model variability and other layout families unmeasured.

The heading-free tables have three static cells that the mapper offered as sample values. Both revisions blocked the scripted proposal. The candidate matched all candidate identity locations. On the Azure mixed sample packet, the candidate matched all identity locations and passed the zero-record report. The body differed from the expected layout with one or three records despite approval. The candidate mapper and scorecard stayed frozen after these results.

### Manager review options

For an unresolved name, use the original Word view to identify whose name belongs at that location. Set the field label and extraction description, choose its offered Word target, and check the draft before confirmation. If Word provides no supported location, use an explicit placeholder in the source and upload the revised document. Existing field edits can move a field between approved scopes. A wrong repeat boundary requires a new analysis of a clearer Word source. [Field editor and section scope](../docs/template-field-editor.md)

### Verification

All 278 Python tests passed with local PostgreSQL and scripted or stubbed model calls. The packaged backend passed a synthetic upload, queued analysis with a stub provider, DOCX preview, original and draft page rendering, and confirmation on a separate Docker network, ports, and PostgreSQL volume. The manifest regenerated byte for byte and Ruff and Git whitespace checks passed.

### Native reflection tool experiment

We tested the tool-reflection branch with live Azure calls on both reference Word templates. Replaying the same saved drafts isolated the repair step from changes in the initial model response.

| Input draft | Live result |
| --- | --- |
| Current template with 18 blockers | The model expanded the employer repeat and resolved the 17 field decisions. The report title and cover branding stayed fixed. Zero blockers after seven tool turns. |
| Previous template with one blocked year | The model kept the shared employer line and selected the year. Zero blockers after seven tool turns. |
| Fresh current analysis | The model resolved seven missing target assignments. The final mapping passed approval validation. |
| Fresh previous analysis | Two fields still overlapped singleton sections the initial model had classified as repeats. In a separate replay of that draft, the model flattened both sections, selected the name slot, and corrected the candidate’s current role source. The resulting mapping passed approval validation. |
| Already mapped previous draft | The draft had no structural blockers, but used assignment values for current title and employer. In four tool turns the model changed both sources to the CV. We checked that the Word placements stayed the same. |

The corrected mappings rendered and reopened as sample Word reports. These are development runs on two files. The final tool set draws on findings from these runs, and the reference files have no exhaustive field-level answer key. Approval validation checks structure and placements. It does not score the semantic accuracy of every mapped field.

### Two-job Word pilot

We uploaded the current and previous reference documents separately and ran the native mapping workflow from each original Word file. We also uploaded two synthetic layouts. A synthetic CV supplied two jobs, 2019–2022 at Example Ltd and 2023–2025 at Pilot Research. The check reopened the generated Word documents and counted the dated rows for each of those employers. A current-employer label and a separate dated job-title row can legitimately contain information about the same job.

| Source | Reopened Word output | Manager review |
| --- | --- | --- |
| Current reference | Both employers appeared once with their own period. The titles appeared on separate dated rows. | 39 warnings. Several sample descriptions and writing instructions remained in the output. |
| Previous reference | Both employers appeared once with their own period. | 12 warnings. Four other career rows still contained sample period masks and wording. |
| Synthetic placement profile | Both jobs rendered and the report title and employment heading were preserved. | 3 warnings. The first run exposed a tool edit to both headings. We analyzed the original again after restricting edits to authored headings. |
| Synthetic appointments | Both jobs rendered under the original column headings. | 3 warnings. Three CV extraction attempts reached the output cap before the model finished its JSON. With the single-line JSON prompt, one run rendered both jobs in 213 output tokens. A repeat finished in 220 output tokens, but the extractor rejected the response during validation and produced no report. |

A separate trial used compact JSON for the first extraction call on every template. The extractor rejected responses on repeat runs of both the current reference and appointments layout. The pilot keeps the original first-attempt prompt and tries compact JSON once when Azure reports truncation. On the final appointments run, both the first call and the automatic retry hit the output cap. The mapping and controlled Word preview passed, but that live run produced no report.

All four final mapping drafts had zero blockers. All warnings indicated that a missing value could leave the surrounding line in place. These counts do not capture leftover sample wording. The current template initially required a reservation of 9,515 tokens for the extraction request on the pilot CV. The final first-attempt request requires 8,906, including the same 3,072-token output allowance. Longer CVs can require larger reservations.

To check saved reports generated from this synthetic CV, run `python -m evals.check_career_preview path/to/report.docx`. The command exits with a failure if either expected employer is missing, repeated, or paired with the wrong period. It checks tab-separated body paragraphs. Heading preservation and leftover template wording were checked separately.

### Report-date handoff

A live template-analysis call started from each original Word document. A separate report-generation call received the approved fields, a synthetic CV and a fixed job date of 3 February 2027.

| Word input | Field selected by the template model | Date returned by the generation model |
| --- | --- | --- |
| Current reference | Standalone cover placeholder `Date` | `2027-02-03` |
| Previous reference | Only `March 2025` on the confidentiality line | `February 2027` |
| Synthetic header | Only `DD/MM/YYYY` after `Issued:` | `03/02/2027` |

All three mapping drafts had zero blockers. The first generation run on the current reference failed extraction validation. A fresh generation call using the same approved fields returned the expected date. The header test also preserved the fixed copyright year in the footer.
