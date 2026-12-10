# Pushing data to DB

This folder owns the database loading stage. The portal defaults to **JSON -> SOT validation -> Load DB -> Database QA -> Reports**. Explicit Load only mode skips SOT and DB QA. The complete SOT/QA sequence is also available through the CLI.

```text
pushing_data_to_db/
  confirm_sot_json.py        SOT -> load -> QA command-line entry point
  general_loader_script.py   selects the asset-specific loader
  loader/                    eight PostgreSQL asset loaders + offline SOT verification
  requirements.txt           loading dependencies
```

Run SOT confirmation from this folder's entry point:

```powershell
python pushing_data_to_db/confirm_sot_json.py --input "path/to/standardized.json" --check-only
```

Omit `--check-only` to continue through loading and database QA after SOT passes.
The CLI uses the existing `sot_checker` reporting workflow. The loader folder also
exports `verify_sot_json` for offline verification and contains
`sot_schema_verifier.py`, `db_schema_verifier.py`, and `source_policy.py`.
Both entry points use the shared CSV, SQL, and source policy files in
`sot_checker/SOT_Guidelines/`. Default CLI reports go to `pushing_data_to_db/reports/`.

The portal calls `pushing_data_to_db.general_loader_script.run_loader` for selected original records. Full pipeline mode first validates the complete file against SOT, loads selected records, then verifies the same selection against PostgreSQL. Load only mode uses record callbacks for committed insertions, skipped duplicates, and rolled-back failures. Shared SOT guidelines and reporting remain in `../sot_checker/`; database QA remains in `../barkr-database-qa/`.

Install the loading dependencies from the workspace root:

```powershell
python -m pip install -r pushing_data_to_db/requirements.txt
```

For a manual load, set `asset_class` and `input_json` in `general_loader_script.py`, configure the shared workspace-root `.env` with `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `DB_PASSWORD`, then run:

```powershell
python pushing_data_to_db/general_loader_script.py
```

Both standalone loaders and database QA read the same workspace-root `.env`, independently of the working directory. Existing process environment variables take precedence. The portal passes the resolved DB settings to the loading stage. Each loader commits per record and skips duplicate JSON IDs. A failed load blocks DB QA; earlier committed records remain. Manual dispatcher execution loads directly; use `pushing_data_to_db/confirm_sot_json.py` for the complete SOT-gated pipeline.
