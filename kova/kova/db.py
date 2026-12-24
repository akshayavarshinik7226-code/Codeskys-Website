import sqlite3
from datetime import datetime, timezone

from flask import current_app, g

MIGRATIONS = [
    # 1: users + audit log
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('admin','student')),
        password_hash TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        failed_logins INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT,
        created_at TEXT NOT NULL,
        last_login_at TEXT
    );
    CREATE TABLE audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        actor_id INTEGER,
        action TEXT NOT NULL,
        target TEXT,
        ip TEXT,
        detail TEXT
    );
    CREATE INDEX idx_audit_ts ON audit_log(ts);
    """,
    # 2: deployment platform — projects, deployments, logs, env, domains, tokens, notifications, settings
    """
    ALTER TABLE users ADD COLUMN plan TEXT NOT NULL DEFAULT 'hobby';
    CREATE TABLE projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        slug TEXT NOT NULL UNIQUE,
        description TEXT NOT NULL DEFAULT '',
        repo_url TEXT NOT NULL,
        repo_full_name TEXT NOT NULL DEFAULT '',
        branch TEXT NOT NULL DEFAULT 'main',
        framework TEXT NOT NULL DEFAULT 'static',
        root_dir TEXT NOT NULL DEFAULT '',
        install_command TEXT NOT NULL DEFAULT '',
        build_command TEXT NOT NULL DEFAULT '',
        output_dir TEXT NOT NULL DEFAULT '',
        start_command TEXT NOT NULL DEFAULT '',
        port INTEGER NOT NULL DEFAULT 3000,
        node_version TEXT NOT NULL DEFAULT '20.x',
        auto_deploy INTEGER NOT NULL DEFAULT 1,
        preview_deploys INTEGER NOT NULL DEFAULT 1,
        is_paused INTEGER NOT NULL DEFAULT 0,
        provider TEXT NOT NULL DEFAULT 'simulator',
        provider_ref TEXT,
        hook_token TEXT NOT NULL,
        current_deployment_id INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_projects_owner ON projects(owner_id);
    CREATE TABLE deployments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued','building','ready','failed','cancelled')),
        stage TEXT NOT NULL DEFAULT 'queued',
        target TEXT NOT NULL DEFAULT 'production' CHECK (target IN ('production','preview')),
        branch TEXT NOT NULL,
        commit_sha TEXT NOT NULL DEFAULT '',
        commit_message TEXT NOT NULL DEFAULT '',
        trigger TEXT NOT NULL DEFAULT 'manual',
        triggered_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        url TEXT,
        provider TEXT NOT NULL DEFAULT 'simulator',
        provider_ref TEXT,
        error TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        duration_ms INTEGER
    );
    CREATE INDEX idx_deploy_project ON deployments(project_id, id DESC);
    CREATE TABLE deploy_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        deployment_id INTEGER NOT NULL REFERENCES deployments(id) ON DELETE CASCADE,
        ts TEXT NOT NULL,
        level TEXT NOT NULL DEFAULT 'info',
        stage TEXT NOT NULL DEFAULT '',
        line TEXT NOT NULL
    );
    CREATE INDEX idx_logs_deploy ON deploy_logs(deployment_id, id);
    CREATE TABLE env_vars (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        is_secret INTEGER NOT NULL DEFAULT 1,
        targets TEXT NOT NULL DEFAULT 'production,preview',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(project_id, key)
    );
    CREATE TABLE domains (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        hostname TEXT NOT NULL UNIQUE COLLATE NOCASE,
        is_primary INTEGER NOT NULL DEFAULT 0,
        is_system INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        verify_token TEXT NOT NULL,
        https INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        verified_at TEXT
    );
    CREATE TABLE api_tokens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        prefix TEXT NOT NULL,
        token_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        last_used_at TEXT,
        expires_at TEXT
    );
    CREATE TABLE notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '',
        link TEXT,
        is_read INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_notif_user ON notifications(user_id, id DESC);
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    ALTER TABLE audit_log ADD COLUMN project_id INTEGER;
    CREATE INDEX idx_audit_project ON audit_log(project_id, id DESC);
    """,
    # 3: git providers, durable job queue, webhooks, rate limits, deployment expiry
    """
    CREATE TABLE git_accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL CHECK (provider IN ('github','gitlab')),
        external_id TEXT NOT NULL,
        username TEXT NOT NULL,
        display_name TEXT NOT NULL DEFAULT '',
        host TEXT NOT NULL DEFAULT '',
        scopes TEXT NOT NULL DEFAULT '',
        token_cipher TEXT NOT NULL,
        refresh_cipher TEXT,
        token_expires_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(user_id, provider)
    );

    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        payload TEXT NOT NULL DEFAULT '{}',
        dedupe_key TEXT UNIQUE,
        state TEXT NOT NULL DEFAULT 'pending'
            CHECK (state IN ('pending','running','done','failed','cancelled')),
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 3,
        run_after TEXT NOT NULL,
        locked_by TEXT,
        locked_until TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_jobs_ready ON jobs(state, run_after);

    CREATE TABLE webhook_deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
        provider TEXT NOT NULL,
        delivery_id TEXT NOT NULL,
        event TEXT NOT NULL DEFAULT '',
        commit_sha TEXT NOT NULL DEFAULT '',
        result TEXT NOT NULL DEFAULT '',
        received_at TEXT NOT NULL,
        UNIQUE(provider, delivery_id)
    );

    CREATE TABLE rate_limits (
        bucket TEXT PRIMARY KEY,
        tokens REAL NOT NULL,
        updated_at TEXT NOT NULL
    );

    ALTER TABLE projects ADD COLUMN git_account_id INTEGER REFERENCES git_accounts(id) ON DELETE SET NULL;
    ALTER TABLE projects ADD COLUMN git_provider TEXT NOT NULL DEFAULT 'github';
    ALTER TABLE projects ADD COLUMN repo_external_id TEXT NOT NULL DEFAULT '';
    ALTER TABLE projects ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE projects ADD COLUMN webhook_secret TEXT NOT NULL DEFAULT '';
    ALTER TABLE projects ADD COLUMN ttl_hours INTEGER NOT NULL DEFAULT 24;
    ALTER TABLE projects ADD COLUMN limits_memory TEXT NOT NULL DEFAULT '512M';
    ALTER TABLE projects ADD COLUMN limits_cpus TEXT NOT NULL DEFAULT '0.5';
    ALTER TABLE projects ADD COLUMN coolify_app_name TEXT NOT NULL DEFAULT '';

    -- deployments gains 'expired' as a terminal state, so the CHECK is rebuilt.
    CREATE TABLE deployments_v3 (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued','building','ready','failed','cancelled','expired')),
        stage TEXT NOT NULL DEFAULT 'queued',
        target TEXT NOT NULL DEFAULT 'production' CHECK (target IN ('production','preview')),
        branch TEXT NOT NULL,
        commit_sha TEXT NOT NULL DEFAULT '',
        commit_message TEXT NOT NULL DEFAULT '',
        trigger TEXT NOT NULL DEFAULT 'manual',
        triggered_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        url TEXT,
        provider TEXT NOT NULL DEFAULT 'simulator',
        provider_ref TEXT,
        error TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        duration_ms INTEGER,
        expires_at TEXT,
        expired_at TEXT,
        teardown_note TEXT
    );
    INSERT INTO deployments_v3 (id, project_id, number, status, stage, target, branch, commit_sha,
        commit_message, trigger, triggered_by, url, provider, provider_ref, error, created_at,
        started_at, finished_at, duration_ms)
      SELECT id, project_id, number, status, stage, target, branch, commit_sha, commit_message,
             trigger, triggered_by, url, provider, provider_ref, error, created_at, started_at,
             finished_at, duration_ms FROM deployments;
    DROP TABLE deployments;
    ALTER TABLE deployments_v3 RENAME TO deployments;
    CREATE INDEX idx_deploy_project ON deployments(project_id, id DESC);
    CREATE INDEX idx_deploy_expiry ON deployments(status, expires_at);
    """,
    # 4: project forms and encrypted environment variable values
    """
    ALTER TABLE env_vars ADD COLUMN value_cipher TEXT;

    CREATE TABLE project_forms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        slug TEXT NOT NULL,
        public_key TEXT NOT NULL UNIQUE,
        fields_json TEXT NOT NULL DEFAULT '[]',
        success_message TEXT NOT NULL DEFAULT 'Thanks — your response has been received.',
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(project_id, slug)
    );
    CREATE INDEX idx_forms_project ON project_forms(project_id, id DESC);

    CREATE TABLE form_submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        form_id INTEGER NOT NULL REFERENCES project_forms(id) ON DELETE CASCADE,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        payload_json TEXT NOT NULL,
        ip_hash TEXT NOT NULL DEFAULT '',
        user_agent TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_form_submissions_form ON form_submissions(form_id, id DESC);
    """,
    # 5: Codeskys authorization (authz) linkage and live-application state.
    #    authz_project_id  -> the ForgeOps authz project (prj_...) this project deploys as
    #    github_repo_id    -> GitHub's numeric id, as VERIFIED by authz (never user input)
    #    github_installation_id -> codeskys-deploy App installation for private repos
    #    deployments.authz_deployment_id -> the deployment-bound credential (dep_...)
    """
    ALTER TABLE projects ADD COLUMN authz_project_id TEXT NOT NULL DEFAULT '';
    ALTER TABLE projects ADD COLUMN github_repo_id INTEGER;
    ALTER TABLE projects ADD COLUMN github_installation_id INTEGER;
    ALTER TABLE projects ADD COLUMN app_state TEXT NOT NULL DEFAULT '';
    ALTER TABLE deployments ADD COLUMN authz_deployment_id TEXT NOT NULL DEFAULT '';
    ALTER TABLE deployments ADD COLUMN authz_revoked_at TEXT;
    """,
    # 6: billing (Razorpay). Additive only. users.plan_expires_at NULL = never expires
    #    (administrator-set plans keep working exactly as before).
    #    payments.status: created | pending | paid | failed | refunded | partially_refunded
    """
    ALTER TABLE users ADD COLUMN plan_expires_at TEXT;
    CREATE TABLE payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ref TEXT NOT NULL UNIQUE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        plan TEXT NOT NULL,
        grants_plan TEXT NOT NULL,
        period_days INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        currency TEXT NOT NULL,
        mode TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'created',
        razorpay_order_id TEXT NOT NULL UNIQUE,
        razorpay_payment_id TEXT NOT NULL DEFAULT '',
        refunded_amount INTEGER NOT NULL DEFAULT 0,
        entitlement_granted INTEGER NOT NULL DEFAULT 0,
        entitlement_until TEXT,
        failure_reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        paid_at TEXT,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_payments_user ON payments(user_id, id DESC);
    CREATE TABLE payment_refunds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        payment_id INTEGER NOT NULL REFERENCES payments(id) ON DELETE RESTRICT,
        razorpay_refund_id TEXT NOT NULL UNIQUE,
        amount INTEGER NOT NULL,
        status TEXT NOT NULL,
        requested_by INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE payment_events (
        event_id TEXT PRIMARY KEY,
        event TEXT NOT NULL,
        received_at TEXT NOT NULL
    );
    """,
    # 7: direct file upload. projects.source_type: 'git' (a repository) or 'upload' (a zip of
    #    files). deployments.source_dir: where the published site lives, relative to
    #    <instance>/uploads (empty until the files have been checked and unpacked).
    """
    ALTER TABLE projects ADD COLUMN source_type TEXT NOT NULL DEFAULT 'git';
    ALTER TABLE deployments ADD COLUMN source_dir TEXT NOT NULL DEFAULT '';
    """,
    # 8: what a Coolify deployment actually ran (sha256 of the generated compose file and of each
    #    variable's value; never the values). '' = unknown, e.g. a linked app with a fresh token.
    """
    ALTER TABLE deployments ADD COLUMN source_fingerprint TEXT NOT NULL DEFAULT '';
    """,
    # 9: credentials Codeskys generated for the databases it runs inside a project's compose stack
    #    (encrypted; no API returns them and no log shows them). They live as long as the database:
    #    removed when the app is torn down (expiry) or the project is deleted.
    """
    CREATE TABLE managed_credentials (
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        value_cipher TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (project_id, key)
    );
    """,
    # 10: paid hosting (₹510 / 30 days, billing.py). users.hosting_until: the end of the paid period
    #     (NULL = never paid); deployments then stay live until hosting_until + the 24 h grace.
    #     hosting_reminded: the hosting_until whose "your paid hosting ended" reminder was sent.
    """
    ALTER TABLE users ADD COLUMN hosting_until TEXT;
    ALTER TABLE users ADD COLUMN hosting_reminded TEXT;
    """,
    # 11: the free (Hobby) plan has ONE clock per project, and email-verified sign-up.
    #    projects.free_expires_at: when the project's single free window ends. Set once, when the
    #      project first goes live; redeploys never move it. NULL until the first successful deploy.
    #    users.free_started_at: when this person's free window first started (so deleting an
    #      expired project and creating another cannot give a second free window).
    #    pending_signups: a sign-up waiting for its email code. Only a HASH of the code is stored.
    #    Existing free projects keep the expiry their live deployment already shows.
    """
    ALTER TABLE users ADD COLUMN free_started_at TEXT;
    ALTER TABLE projects ADD COLUMN free_expires_at TEXT;
    UPDATE projects SET free_expires_at = COALESCE(
        (SELECT d.expires_at FROM deployments d
           WHERE d.id = projects.current_deployment_id AND d.expires_at IS NOT NULL),
        (SELECT d.expires_at FROM deployments d
           WHERE d.project_id = projects.id AND d.expires_at IS NOT NULL ORDER BY d.id DESC LIMIT 1))
      WHERE owner_id IN (SELECT id FROM users WHERE plan = 'hobby' AND hosting_until IS NULL);
    UPDATE users SET free_started_at = (
        SELECT MIN(d.created_at) FROM deployments d JOIN projects p ON p.id = d.project_id
          WHERE p.owner_id = users.id AND d.expires_at IS NOT NULL)
      WHERE plan = 'hobby' AND hosting_until IS NULL;
    CREATE TABLE pending_signups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        code_hash TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        sends INTEGER NOT NULL DEFAULT 1,
        expires_at TEXT NOT NULL,
        last_sent_at TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    # 12: manual UPI payments. A person picks a plan, pays to the Codeskys UPI ID in their own UPI
    #     app, then types the 12-digit transaction ID (UTR). An administrator checks the bank app and
    #     approves; approval sets users.hosting_until exactly like a Razorpay payment does.
    #     The same transaction ID can only be used once (unique while submitted or approved).
    """
    CREATE TABLE upi_payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ref TEXT NOT NULL UNIQUE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        plan_code TEXT NOT NULL,
        plan_name TEXT NOT NULL,
        period_days INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        user_name TEXT NOT NULL,
        user_email TEXT NOT NULL,
        utr TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'awaiting_payment',
        note TEXT NOT NULL DEFAULT '',
        entitlement_until TEXT,
        created_at TEXT NOT NULL,
        submitted_at TEXT,
        decided_at TEXT,
        decided_by INTEGER
    );
    CREATE UNIQUE INDEX upi_utr_in_use ON upi_payments(utr)
        WHERE utr IS NOT NULL AND status IN ('submitted', 'approved');
    CREATE INDEX upi_by_user ON upi_payments(user_id, id);
    """,
    # 13: one account per browser. A browser gets a random token in a long-lived cookie; the token's hash is
    #     linked to the first ordinary account used on it. An administrator's browser is flagged and unlimited.
    """
    CREATE TABLE browser_links (
        device_hash TEXT PRIMARY KEY,
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
        is_admin_device INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL
    );
    CREATE INDEX browser_links_user ON browser_links(user_id);
    """,
    # 14: platform upgrade v2 (merged after the live 7-13). Additive only; every existing row keeps working unchanged.
    #    (V2's projects.source column is not added: the live projects.source_type of migration 7 is used.)
    #    projects.spa_fallback  static hosting: unknown extensionless paths serve index.html
    #    deployments.artifact_digest  sha256 of the uploaded archive (static uploads only)
    #    deployments.config_snapshot  JSON of the build settings this deployment was made with
    #    outgoing_webhooks / outgoing_deliveries  signed event notifications to student URLs
    """
    ALTER TABLE projects ADD COLUMN spa_fallback INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE deployments ADD COLUMN artifact_digest TEXT NOT NULL DEFAULT '';
    ALTER TABLE deployments ADD COLUMN config_snapshot TEXT NOT NULL DEFAULT '';
    -- api_tokens.scope: 'full' (every existing token, unchanged) | 'deploy' | 'read'
    ALTER TABLE api_tokens ADD COLUMN scope TEXT NOT NULL DEFAULT 'full';
    CREATE TABLE outgoing_webhooks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        url TEXT NOT NULL,
        secret_cipher TEXT NOT NULL,
        events TEXT NOT NULL DEFAULT 'deploy.started,deploy.ready,deploy.failed',
        is_active INTEGER NOT NULL DEFAULT 1,
        last_status TEXT NOT NULL DEFAULT '',
        last_delivery_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_outhooks_project ON outgoing_webhooks(project_id);
    CREATE TABLE outgoing_deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        webhook_id INTEGER NOT NULL REFERENCES outgoing_webhooks(id) ON DELETE CASCADE,
        event TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','delivered','failed')),
        attempts INTEGER NOT NULL DEFAULT 0,
        response_code INTEGER,
        error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        delivered_at TEXT
    );
    CREATE INDEX idx_outdeliv_hook ON outgoing_deliveries(webhook_id, id DESC);
    CREATE TABLE metrics_samples (
        ts TEXT PRIMARY KEY,
        cpu_percent REAL,
        load1 REAL,
        mem_used_bytes INTEGER,
        mem_total_bytes INTEGER,
        disk_used_bytes INTEGER,
        disk_total_bytes INTEGER,
        live_deployments INTEGER,
        building INTEGER,
        queue_depth INTEGER
    );
    """,
    # 15: managed databases on shared instances (kova.dbservice). Additive only.
    """
    CREATE TABLE managed_databases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        engine TEXT NOT NULL CHECK (engine IN ('postgresql','pgvector','mysql')),
        db_name TEXT NOT NULL UNIQUE,
        username TEXT NOT NULL UNIQUE,
        password_cipher TEXT NOT NULL,
        host TEXT NOT NULL,
        port INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','read_only','suspended','deleted')),
        quota_mb INTEGER NOT NULL,
        size_bytes INTEGER,
        size_checked_at TEXT,
        env_key TEXT NOT NULL DEFAULT 'DATABASE_URL',
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_managed_databases_project ON managed_databases(project_id, status);
    """,
    # 16: managed S3-compatible object storage (kova.objectstore, Garage). Additive only.
    """
    CREATE TABLE storage_buckets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        bucket TEXT NOT NULL UNIQUE,
        bucket_id TEXT NOT NULL,
        access_key_id TEXT NOT NULL,
        secret_cipher TEXT NOT NULL,
        quota_mb INTEGER NOT NULL,
        max_objects INTEGER NOT NULL,
        size_bytes INTEGER,
        objects INTEGER,
        size_checked_at TEXT,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','deleted')),
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_storage_buckets_project ON storage_buckets(project_id, status);
    """,
    # 17: serverless functions (kova.functions): immutable versions, encrypted secrets, invocation log. Additive only.
    """
    CREATE TABLE functions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        runtime TEXT NOT NULL,
        active_version_id INTEGER,
        http_enabled INTEGER NOT NULL DEFAULT 0,
        schedule TEXT NOT NULL DEFAULT '',
        last_scheduled TEXT,
        events TEXT NOT NULL DEFAULT '',
        hook_id TEXT NOT NULL UNIQUE,
        hook_secret_cipher TEXT NOT NULL DEFAULT '',
        timeout_s INTEGER NOT NULL,
        memory_mb INTEGER NOT NULL,
        concurrency INTEGER NOT NULL,
        retries INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused')),
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (project_id, name)
    );
    CREATE TABLE function_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        function_id INTEGER NOT NULL REFERENCES functions(id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        code TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        UNIQUE (function_id, number)
    );
    CREATE TABLE function_secrets (
        function_id INTEGER NOT NULL REFERENCES functions(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        value_cipher TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (function_id, key)
    );
    CREATE TABLE function_invocations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        function_id INTEGER NOT NULL REFERENCES functions(id) ON DELETE CASCADE,
        project_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        version INTEGER,
        trigger TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued','running','retrying','ok','error','timeout','oom','dead','cancelled')),
        attempt INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 1,
        requeues INTEGER NOT NULL DEFAULT 0,
        event_json TEXT NOT NULL DEFAULT 'null',
        result_json TEXT,
        logs TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        duration_ms INTEGER,
        run_after TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT
    );
    CREATE INDEX idx_fn_invocations_fn ON function_invocations(function_id, id);
    CREATE INDEX idx_fn_invocations_owner ON function_invocations(owner_id, created_at);
    CREATE INDEX idx_fn_invocations_status ON function_invocations(status, created_at);
    """,
    # 18: managed Redis and MongoDB (kova.dbservice). Rebuilds managed_databases only to widen the engine
    # CHECK; every row and id is copied unchanged.
    """
    CREATE TABLE managed_databases_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        engine TEXT NOT NULL CHECK (engine IN ('postgresql','pgvector','mysql','redis','mongodb')),
        db_name TEXT NOT NULL UNIQUE,
        username TEXT NOT NULL UNIQUE,
        password_cipher TEXT NOT NULL,
        host TEXT NOT NULL,
        port INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','read_only','suspended','deleted')),
        quota_mb INTEGER NOT NULL,
        size_bytes INTEGER,
        size_checked_at TEXT,
        env_key TEXT NOT NULL DEFAULT 'DATABASE_URL',
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    INSERT INTO managed_databases_new SELECT * FROM managed_databases;
    DROP TABLE managed_databases;
    ALTER TABLE managed_databases_new RENAME TO managed_databases;
    CREATE INDEX idx_managed_databases_project ON managed_databases(project_id, status);
    CREATE TABLE managed_database_usage (
        database_id INTEGER NOT NULL REFERENCES managed_databases(id) ON DELETE CASCADE,
        ts TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        healthy INTEGER NOT NULL DEFAULT 1
    );
    CREATE INDEX idx_managed_database_usage ON managed_database_usage(database_id, ts);
    """,
    # 19: monitoring and the public status page (kova.monitor). Additive only.
    """
    CREATE TABLE uptime_checks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        ts TEXT NOT NULL, ok INTEGER NOT NULL, status_code INTEGER, latency_ms INTEGER, error TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_uptime_checks ON uptime_checks(project_id, ts);
    CREATE TABLE monitor_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, subject TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('open','closed')),
        detail TEXT NOT NULL DEFAULT '', opened_at TEXT NOT NULL, closed_at TEXT
    );
    CREATE INDEX idx_monitor_alerts ON monitor_alerts(project_id, state);
    CREATE TABLE component_checks (component TEXT NOT NULL, ts TEXT NOT NULL, ok INTEGER NOT NULL, latency_ms INTEGER,
                                   detail TEXT NOT NULL DEFAULT '');
    CREATE INDEX idx_component_checks ON component_checks(component, ts);
    CREATE TABLE ssl_checks (hostname TEXT PRIMARY KEY COLLATE NOCASE, checked_at TEXT NOT NULL, expires_at TEXT,
                             error TEXT NOT NULL DEFAULT '');
    CREATE TABLE incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK (kind IN ('incident','maintenance')),
        title TEXT NOT NULL, impact TEXT NOT NULL, status TEXT NOT NULL, components TEXT NOT NULL DEFAULT '',
        starts_at TEXT, ends_at TEXT, created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, resolved_at TEXT
    );
    CREATE TABLE incident_updates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
        ts TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL, created_by INTEGER REFERENCES users(id) ON DELETE SET NULL
    );
    CREATE TABLE app_metrics (
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        ts TEXT NOT NULL, cpu_pct REAL, mem_bytes INTEGER, mem_limit INTEGER, net_rx INTEGER, net_tx INTEGER,
        blk_read INTEGER, blk_write INTEGER, containers INTEGER
    );
    CREATE INDEX idx_app_metrics ON app_metrics(project_id, ts);
    CREATE TABLE site_traffic (
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        hour TEXT NOT NULL, requests INTEGER NOT NULL DEFAULT 0, errors_4xx INTEGER NOT NULL DEFAULT 0,
        errors_5xx INTEGER NOT NULL DEFAULT 0, bytes_out INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (project_id, hour)
    );
    """,
    # 20: teams, project sharing and invitations (kova.teams). Additive only: projects without a team
    # or members behave exactly as before (owner + platform administrators).
    """
    CREATE TABLE teams (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL
    );
    CREATE TABLE team_members (
        team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('owner','admin','developer','viewer')),
        added_at TEXT NOT NULL,
        PRIMARY KEY (team_id, user_id)
    );
    CREATE INDEX idx_team_members_user ON team_members(user_id);
    CREATE TABLE project_members (
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('admin','developer','viewer')),
        added_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        added_at TEXT NOT NULL,
        PRIMARY KEY (project_id, user_id)
    );
    CREATE INDEX idx_project_members_user ON project_members(user_id);
    CREATE TABLE invitations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        team_id INTEGER REFERENCES teams(id) ON DELETE CASCADE,
        project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
        email TEXT NOT NULL COLLATE NOCASE,
        role TEXT NOT NULL CHECK (role IN ('admin','developer','viewer')),
        token_hash TEXT NOT NULL UNIQUE,
        invited_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL, expires_at TEXT NOT NULL, accepted_at TEXT, revoked_at TEXT,
        CHECK ((team_id IS NULL) != (project_id IS NULL))
    );
    ALTER TABLE projects ADD COLUMN team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL;
    """,
    # 21: server-side session records and two-step sign-in (kova.mfa). Additive only.
    """
    CREATE TABLE user_sessions (
        id TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, ip TEXT NOT NULL DEFAULT '',
        user_agent TEXT NOT NULL DEFAULT '', revoked_at TEXT
    );
    CREATE INDEX idx_user_sessions_user ON user_sessions(user_id, revoked_at);
    CREATE TABLE user_mfa (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        secret_enc TEXT NOT NULL, created_at TEXT NOT NULL, enabled_at TEXT, last_step INTEGER,
        recovery_hashes TEXT NOT NULL DEFAULT '[]'
    );
    """,
    # 22: form attachments, notifications and webhooks (kova.forms). Additive only: existing forms keep
    # notifying nobody until their owner turns it on.
    """
    ALTER TABLE project_forms ADD COLUMN notify_emails TEXT NOT NULL DEFAULT '';
    CREATE TABLE form_attachments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES form_submissions(id) ON DELETE CASCADE,
        form_id INTEGER NOT NULL REFERENCES project_forms(id) ON DELETE CASCADE,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        field TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL, mime TEXT NOT NULL,
        sha256 TEXT NOT NULL, stored_name TEXT NOT NULL, created_at TEXT NOT NULL
    );
    CREATE INDEX idx_form_attachments ON form_attachments(submission_id);
    CREATE INDEX idx_form_attachments_project ON form_attachments(project_id);
    """,
    # 23: institutions, cohorts, assignments and verified submissions (kova.institutions). Additive only.
    """
    CREATE TABLE institutions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL, created_at TEXT NOT NULL
    );
    CREATE TABLE institution_staff (
        institution_id INTEGER NOT NULL REFERENCES institutions(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('admin','mentor','reviewer')), added_at TEXT NOT NULL,
        PRIMARY KEY (institution_id, user_id)
    );
    CREATE INDEX idx_institution_staff_user ON institution_staff(user_id);
    CREATE TABLE cohorts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        institution_id INTEGER NOT NULL REFERENCES institutions(id) ON DELETE CASCADE,
        name TEXT NOT NULL, starts_at TEXT, ends_at TEXT, plan TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE cohort_students (
        cohort_id INTEGER NOT NULL REFERENCES cohorts(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        added_at TEXT NOT NULL, PRIMARY KEY (cohort_id, user_id)
    );
    CREATE INDEX idx_cohort_students_user ON cohort_students(user_id);
    CREATE TABLE assignments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cohort_id INTEGER NOT NULL REFERENCES cohorts(id) ON DELETE CASCADE,
        title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', starter_repo_url TEXT, due_at TEXT,
        requirements_json TEXT NOT NULL DEFAULT '{}', created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE assignment_submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        assignment_id INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        status TEXT NOT NULL CHECK (status IN ('verified','failed')), late INTEGER NOT NULL DEFAULT 0,
        live_url TEXT, commit_sha TEXT, verification_json TEXT NOT NULL DEFAULT '{}', submitted_at TEXT NOT NULL,
        review_state TEXT CHECK (review_state IN ('approved','changes_requested')), grade TEXT, review_note TEXT,
        reviewer_id INTEGER REFERENCES users(id) ON DELETE SET NULL, reviewed_at TEXT,
        UNIQUE (assignment_id, user_id)
    );
    CREATE INDEX idx_assignment_submissions_project ON assignment_submissions(project_id);
    """,
    # 24: per-person plan limit overrides set by administrators (kova.entitlements). Additive only.
    """
    CREATE TABLE plan_overrides (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        limits_json TEXT NOT NULL DEFAULT '{}', note TEXT NOT NULL DEFAULT '',
        set_by INTEGER REFERENCES users(id) ON DELETE SET NULL, set_at TEXT NOT NULL
    );
    """,
    # 25: CI/CD pipelines (kova.pipelines). Additive only.
    """
    CREATE TABLE pipeline_configs (
        project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
        yaml TEXT NOT NULL, updated_by INTEGER REFERENCES users(id) ON DELETE SET NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE pipeline_secrets (
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        key TEXT NOT NULL, value_enc TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (project_id, key)
    );
    CREATE TABLE pipeline_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        number INTEGER NOT NULL, trigger TEXT NOT NULL, branch TEXT NOT NULL DEFAULT '', commit_sha TEXT NOT NULL DEFAULT '',
        pr_number INTEGER, status TEXT NOT NULL, config_json TEXT NOT NULL, error TEXT, workspace_ready INTEGER NOT NULL DEFAULT 0,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL, created_at TEXT NOT NULL, finished_at TEXT
    );
    CREATE INDEX idx_pipeline_runs ON pipeline_runs(project_id, id DESC);
    CREATE TABLE pipeline_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL REFERENCES pipeline_runs(id) ON DELETE CASCADE,
        name TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL, needs_json TEXT NOT NULL, spec_json TEXT NOT NULL,
        attempt INTEGER NOT NULL DEFAULT 0, exit_code INTEGER, log TEXT, approved_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        approved_at TEXT, deployment_id INTEGER, started_at TEXT, finished_at TEXT, duration_ms INTEGER
    );
    CREATE INDEX idx_pipeline_jobs ON pipeline_jobs(run_id);
    CREATE TABLE pipeline_artifacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES pipeline_jobs(id) ON DELETE CASCADE,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        size INTEGER NOT NULL, sha256 TEXT NOT NULL, stored_name TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL
    );
    """,
    # 26: optional AI gateway (kova.aigateway). Additive only; unused until an administrator adds a provider.
    """
    CREATE TABLE ai_providers (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, base_url TEXT NOT NULL, api_key_enc TEXT,
        models TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 10, enabled INTEGER NOT NULL DEFAULT 1,
        price_in_per_1k REAL NOT NULL DEFAULT 0, price_out_per_1k REAL NOT NULL DEFAULT 0,
        monthly_budget_usd REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL
    );
    CREATE TABLE ai_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name TEXT NOT NULL, prefix TEXT NOT NULL, key_hash TEXT NOT NULL UNIQUE, monthly_tokens INTEGER NOT NULL DEFAULT 0,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL, created_at TEXT NOT NULL, revoked_at TEXT
    );
    CREATE TABLE ai_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
        user_id INTEGER REFERENCES users(id) ON DELETE SET NULL, project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
        key_id INTEGER, provider_id INTEGER, model TEXT NOT NULL, prompt_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0, cost_micro INTEGER NOT NULL DEFAULT 0, latency_ms INTEGER,
        status TEXT NOT NULL, estimated INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_ai_usage_user ON ai_usage(user_id, ts);
    CREATE INDEX idx_ai_usage_key ON ai_usage(key_id, ts);
    """,
    # 27: persistent application volumes (kova.volumes). Additive only.
    """
    CREATE TABLE project_volumes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name TEXT NOT NULL, mount_path TEXT NOT NULL, size_mb INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('active','detached','deleting','deleted')),
        protected INTEGER NOT NULL DEFAULT 1, used_bytes INTEGER, measured_at TEXT, created_at TEXT NOT NULL, deleted_at TEXT
    );
    CREATE INDEX idx_project_volumes ON project_volumes(project_id, status);
    CREATE TABLE deleted_volume_names (name TEXT NOT NULL, project_slug TEXT NOT NULL, deleted_at TEXT NOT NULL);
    """,
    # 28: richer container metrics from the host collector (kova.monitor.ingest). Additive only: nullable
    # columns, older samples simply have no value for them.
    """
    ALTER TABLE app_metrics ADD COLUMN cpu_limit REAL;
    ALTER TABLE app_metrics ADD COLUMN pids INTEGER;
    ALTER TABLE app_metrics ADD COLUMN restarts INTEGER;
    ALTER TABLE app_metrics ADD COLUMN uptime_s INTEGER;
    ALTER TABLE app_metrics ADD COLUMN health TEXT;
    ALTER TABLE app_metrics ADD COLUMN disk_bytes INTEGER;
    """,
    # 29: MariaDB as its own managed engine next to MySQL 8.4 (kova.dbservice). Rebuilds managed_databases only
    # to widen the engine CHECK; every row and id is copied unchanged.
    """
    CREATE TABLE managed_databases_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        engine TEXT NOT NULL CHECK (engine IN ('postgresql','pgvector','mysql','mariadb','redis','mongodb')),
        db_name TEXT NOT NULL UNIQUE,
        username TEXT NOT NULL UNIQUE,
        password_cipher TEXT NOT NULL,
        host TEXT NOT NULL,
        port INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','read_only','suspended','deleted')),
        quota_mb INTEGER NOT NULL,
        size_bytes INTEGER,
        size_checked_at TEXT,
        env_key TEXT NOT NULL DEFAULT 'DATABASE_URL',
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    INSERT INTO managed_databases_new SELECT * FROM managed_databases;
    DROP TABLE managed_databases;
    ALTER TABLE managed_databases_new RENAME TO managed_databases;
    CREATE INDEX idx_managed_databases_project ON managed_databases(project_id, status);
    """,
    # 30: project reviews (kova.projectdata): each run of the evidence-based assessment of a project's source,
    # configuration, security settings and deployment state, kept as history for comparison.
    """
    CREATE TABLE project_reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        deployment_id INTEGER REFERENCES deployments(id) ON DELETE SET NULL,
        status TEXT NOT NULL CHECK (status IN ('completed','failed')),
        scope TEXT NOT NULL,
        summary TEXT NOT NULL,
        findings TEXT NOT NULL,
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        duration_ms INTEGER
    );
    CREATE INDEX idx_project_reviews_project ON project_reviews(project_id, id);
    """,
    # 31: edge request log (kova.infra): one row per request Codeskys serves for a project (masked client address,
    # no bodies, no cookies), matched against fixed detection rules. Kept 14 days / 20,000 rows per project.
    """
    CREATE TABLE edge_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        ts TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, query TEXT NOT NULL DEFAULT '',
        status INTEGER NOT NULL, ms REAL, bytes INTEGER NOT NULL DEFAULT 0, client TEXT NOT NULL, scope TEXT NOT NULL,
        ua TEXT NOT NULL DEFAULT '', ua_class TEXT NOT NULL DEFAULT '', referer TEXT NOT NULL DEFAULT '',
        encoding TEXT NOT NULL DEFAULT '', cache TEXT NOT NULL DEFAULT '', content_type TEXT NOT NULL DEFAULT '',
        signals TEXT NOT NULL DEFAULT '', host TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_edge_requests ON edge_requests(project_id, ts);
    """,
    # 32: program projects (kova.reader): the two links of a person's project and the last time a project was read
    """
    CREATE TABLE project_links (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        live_url TEXT NOT NULL,
        github_url TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, live_url)
    );
    CREATE TABLE project_reads (
        project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
        profile TEXT NOT NULL,
        live_url TEXT NOT NULL,
        github_url TEXT NOT NULL,
        summary TEXT NOT NULL,
        read_at TEXT NOT NULL
    );
    """,
]


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def migrate(path: str) -> int:
    """Apply pending migrations. Returns the resulting schema version.

    Foreign keys and the modern ALTER TABLE rewrite are both disabled while a
    migration runs: migration 3 rebuilds ``deployments`` to widen a CHECK
    constraint, and with foreign keys on, dropping the old table would cascade
    away every row in ``deploy_logs``.
    """
    conn = connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA legacy_alter_table = ON")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
        row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
        current = row["v"] or 0
        for number, script in enumerate(MIGRATIONS, start=1):
            if number > current:
                conn.executescript(script)
                conn.execute("INSERT INTO schema_version (version) VALUES (?)", (number,))
                conn.commit()
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:  # pragma: no cover - would mean a bad migration shipped
            raise RuntimeError(f"Migration left dangling references: {[tuple(b) for b in broken[:5]]}")
        conn.execute("PRAGMA legacy_alter_table = OFF")
        conn.execute("PRAGMA foreign_keys = ON")
        return len(MIGRATIONS)
    finally:
        conn.close()


def audit(action: str, actor_id=None, target=None, ip=None, detail=None, project_id=None):
    db = get_db()
    db.execute(
        "INSERT INTO audit_log (ts, actor_id, action, target, ip, detail, project_id) VALUES (?,?,?,?,?,?,?)",
        (utcnow(), actor_id, action, target, ip, detail, project_id),
    )
    db.commit()


def get_setting(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str):
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, utcnow()),
    )
    conn.commit()
