# Volume agent (host)

Persistent app volumes are Docker named volumes `csv-<project>-<name>` that Codeskys adds to each
deployment's compose file. The website never touches Docker; this agent does the host-side work.
**Owner approval needed before installing on the VPS.**

* `sync` every 10 minutes (cron or a systemd timer): sizes → website (quota alerts), and removal of the
  volumes the website lists as deleted — only `csv-*` names, only when no container uses them.
  Environment: `CODESKYS_URL`, `CODESKYS_AGENT_TOKEN` (= the website's `KOVA_METRICS_INGEST_TOKEN`).
* `backup` / `restore` / `verify`: encrypted with the platform backup key
  (`CODESKYS_PLATFORM_BACKUP_KEY_FILE`); restore needs the app stopped (Coolify → Stop) and an empty
  volume unless `--force`. Copy backups off the server as for the platform backups.
* Needs the `python:3.12-alpine` image locally (`CODESKYS_VOLUME_TOOL_IMAGE` to change it).
* Hard size limits need filesystem quotas (XFS project quotas or a size-limited volume driver); without
  them the size is a measured quota with alerts, not a ceiling. Coolify prefixes compose volume names
  with the application id, so names stay stable for one Coolify app across redeploys.
