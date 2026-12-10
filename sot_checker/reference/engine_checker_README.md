# SOT checker

`confirm_sot_json.py` checks standardized JSON against the asset's existing SOT definitions in `barkr-database-qa/config/sot_feature_rules/` and column restrictions in `barkr-database-qa/verified-barkr-database.sql`.

The supplied script is preserved unchanged in `reference/confirm_sot_json.py`. Its missing `loader.verify_sot_json` dependency is provided by `loader.py`; the working entry point adds configurable paths, reports, and automatic QA execution.

From the workspace root:

```powershell
python -m pip install -r sot_checker/requirements.txt
# Install the existing engine's dependencies for the automatic QA stage, including its Word-report dependency.
python -m pip install -r barkr-database-qa/requirements.txt
python sot_checker/confirm_sot_json.py --input "path/to/standardized.json"
```

The SOT checker itself uses Python's standard library. `psycopg2-binary` and `python-dotenv` are the database/environment dependencies you listed. They do not replace the full QA engine's requirements.

The default flow is **JSON → SOT check → report → on PASS, automated JSON-to-database QA**. SOT failure returns exit code 1 and prevents the QA stage from starting. A pass automatically runs the existing portal bridge in `check` mode against the same input file, using a read-only PostgreSQL session and the existing engine `.env`. It does not load data into the database. The QA adapter repeats SOT validation before consuming the file. Database/configuration errors return exit code 2; QA findings return exit code 1; a complete pass returns 0.

To validate without a database connection:

```powershell
python sot_checker/confirm_sot_json.py --input "path/to/standardized.json" --check-only
# Or automatically run local JSON QA after SOT passes:
python sot_checker/confirm_sot_json.py --input "path/to/standardized.json" --qa-mode input
```

Use `--output "path/to/sot_report.json"`, `--database-schema "path/to/schema.sql"`, `--project "path/to/barkr-database-qa"`, and `--qa-output "path/to/qa-reports"` to override locations. Defaults create a unique run folder under `sot_checker/reports/` containing `sot_report.json` and a `qa/` folder with the QA artifacts.

SOT reports include PASS/FAIL, input and rules fingerprints, record/check counts, and field-level failures with actual values and expected rules. Invalid/empty JSON, missing rules/schema, and unavailable checks fail the gate. Supported shapes are arrays, a single record, `records`/`data`/`items`/`rows` wrappers, and objects keyed by table name. Nested `asset_price[]` entries are checked too.

Validation covers configured datatypes, required keys/values, nullable fields, UUIDs, unique values, dates, allowed values, URLs, currency codes, whitespace, placeholders, numeric ranges, and direct mapped PostgreSQL column restrictions. Integer/numeric text is accepted when parseable, matching the engine's existing conversion behavior. The supplied public pg_dump CREATE TABLE format is supported; SQL is never executed. Database-generated IDs and lookup foreign keys are checked by the subsequent DB QA stage. `source_fidelity` and `default_when_missing_source` are descriptive source/loader policies; this gate has no original-source evidence and does not infer defaults or execute arbitrary prose in SOT descriptions. Unknown rule tags and unsupported mapped database datatypes fail with a report.

In the portal, **Input JSON QA** and **JSON → Database QA** now require SOT validation before QA starts. The whole supplied JSON must pass, including records outside a requested asset/listing limit. Database discovery runs have no input JSON and keep their existing behavior. Portal run reports include `sot_findings.csv` for preview/download and retain `sot_report.json` in the run artifacts. Existing QA Review can correct identifiable fields and rerun the gate.

Tests (with the QA development dependencies installed):

```powershell
python -m pytest sot_checker/tests barkr-qa-portal/bridge/test_qa_bridge.py barkr-qa-portal/bridge/test_review_tools.py -q
```
