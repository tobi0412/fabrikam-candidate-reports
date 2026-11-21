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
