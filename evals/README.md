# CV extraction evaluations

The live suite scores classification, mapped fields, and supporting citations across nine synthetic documents. Each case uses a fixed Word template mapping and a PDF generated in memory. The expected results and checks live in [cases.py](cases.py). The Azure entry point is [run_live.py](run_live.py).

## Run the suite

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

## Live comparison

Each row is one completed run on the same nine synthetic documents and Azure deployment. A case passes when every check for it passes. Elapsed time includes waiting for quota.

| Extractor                                                        | Cases passed | Checks passed | Azure calls | Azure tokens | Elapsed |
| ---------------------------------------------------------------- | -----------: | ------------: | ----------: | -----------: | ------: |
| Original (`bd08997`)                                             |          6/9 |         59/63 |          11 |       20,184 |   604 s |
| Separate classification and extraction (`61685e0`)               |          6/9 |         51/63 |          14 |       14,245 |   306 s |
| Combined extraction with mapping and page references (`0b941bb`) |          9/9 |         63/63 |          11 |       24,840 |   603 s |
| Refined two-stage extraction (`156479e`)                         |          9/9 |         63/63 |          15 |       17,541 |   363 s |

The initial two-stage extractor rejected the standard CV. Both refined extractors passed all nine cases in the runs shown. In two additional focused runs of the combined extractor on the letter plus scanned CV, the scores were 6/7 and 7/7. The missed check was the candidate-name citation.

On a separate ten-document synthetic set, refined two-stage classified all ten correctly and passed five cases end to end. Refined combined classified nine correctly and passed six end to end. After prompt changes, only the previously failing cases were rerun. Two-stage passed four of five and combined passed three of four. Both still missed four citation checks on the scanned CV.
