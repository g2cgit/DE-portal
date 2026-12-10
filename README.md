# Barkr Automated Database QA Portal

An Angular and Java Spring Boot website for the existing `barkr-database-qa` engine. The portal follows the black-and-gold workspace and inline execution workflow in `Barkr_DE_Portal.pptx`, scoped to automated QA.

From this folder, run:

```powershell
.\Start-Portal.ps1
```

Open **http://127.0.0.1:8080**. Keep the terminal open; Ctrl+C stops the server. The script builds Angular, runs the backend tests, packages the frontend into Spring Boot, and serves both from one address. The initial build downloads dependencies. Later, ` .\Start-Portal.ps1 -SkipBuild` starts the existing build.

All pipeline stages use the workspace-root `.env` for database configuration (`DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`). Use **Configuration → Database connection** to choose a Cloud SQL instance, database, and user, or enter a manual connection. Cloud SQL lists come from the installed `gcloud` CLI and its signed-in account. **Test connection** performs a read-only connection check; **Save settings** updates `.env` for new portal runs without restarting. Passwords are masked, the eye button reveals only the password you enter, and leaving it blank preserves the saved password for the same host and user. Settings cannot be saved during an active pipeline.

The Windows launcher also reads `JAVA_HOME` from `.env`. To configure a new workspace, copy [.env.example](.env.example) to `.env` and fill in the values. Nested `.env` files are not loaded. Portal runs use the current root `.env` even if the launcher inherited older database variables; standalone CLI runs retain explicit environment overrides. The real `.env` is ignored by version control. Restart the backend after changing launcher settings such as `JAVA_HOME`.

See [the portal README](barkr-qa-portal/README.md) for requirements, development commands, environment settings, and verification.

The copied QA engine remains in `barkr-database-qa/`. Its original source project outside this workspace is unchanged.

The portal defaults to **JSON -> SOT validation -> Load to DB -> Database QA -> Reports**. SOT errors block loading; loading errors block database QA. Listing limits and individual selections determine which records are loaded and verified after the complete file passes SOT. The mode selector also offers SOT with local JSON QA, read-only Database QA, and explicit Load only. Every database stage uses the shared root `.env`. See the [push stage](pushing_data_to_db/README.md) and [SOT checker](sot_checker/README.md).
