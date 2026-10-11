/*
  SQL Server schema for app/storage/persistence.py.

  Run this script in the target database. It creates missing tables and the
  active-followup unique index; it does not alter existing tables or migrate
  data from SQLite. JSON documents and ISO-8601 timestamps remain text to
  match the current application model. workspace is limited to 450 characters
  to fit SQL Server's clustered-index key limit.
*/
SET NOCOUNT ON;

IF OBJECT_ID(N'dbo.work_items', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.work_items (
        id INT IDENTITY(1,1) NOT NULL,
        source NVARCHAR(32) NOT NULL,
        external_id NVARCHAR(255) NOT NULL,
        source_revision NVARCHAR(255) NULL,
        [type] NVARCHAR(128) NOT NULL,
        [state] NVARCHAR(64) NOT NULL,
        title NVARCHAR(2048) NOT NULL,
        description NVARCHAR(MAX) NOT NULL,
        repository NVARCHAR(512) NOT NULL,
        base_branch NVARCHAR(255) NULL,
        branch NVARCHAR(255) NOT NULL,
        workspace NVARCHAR(MAX) NOT NULL,
        source_metadata NVARCHAR(MAX) NULL,
        created_at NVARCHAR(40) NOT NULL,
        updated_at NVARCHAR(40) NOT NULL,
        CONSTRAINT PK_work_items PRIMARY KEY CLUSTERED (id)
    );
END;

IF OBJECT_ID(N'dbo.workflow_runs', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.workflow_runs (
        id INT IDENTITY(1,1) NOT NULL,
        work_item_id INT NOT NULL,
        workflow_name NVARCHAR(255) NOT NULL,
        [status] NVARCHAR(64) NOT NULL,
        gate_status NVARCHAR(128) NULL,
        current_step NVARCHAR(255) NULL,
        started_at NVARCHAR(40) NOT NULL,
        finished_at NVARCHAR(40) NULL,
        CONSTRAINT PK_workflow_runs PRIMARY KEY CLUSTERED (id),
        CONSTRAINT FK_workflow_runs_work_items
            FOREIGN KEY (work_item_id) REFERENCES dbo.work_items (id)
    );
END;

IF OBJECT_ID(N'dbo.step_runs', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.step_runs (
        id INT IDENTITY(1,1) NOT NULL,
        workflow_run_id INT NOT NULL,
        step_id NVARCHAR(255) NOT NULL,
        step_type NVARCHAR(64) NOT NULL,
        [status] NVARCHAR(64) NOT NULL,
        started_at NVARCHAR(40) NOT NULL,
        finished_at NVARCHAR(40) NULL,
        attempt INT NOT NULL,
        exit_code INT NULL,
        stdout NVARCHAR(MAX) NULL,
        stderr NVARCHAR(MAX) NULL,
        CONSTRAINT PK_step_runs PRIMARY KEY CLUSTERED (id),
        CONSTRAINT FK_step_runs_workflow_runs
            FOREIGN KEY (workflow_run_id) REFERENCES dbo.workflow_runs (id)
    );
END;

IF OBJECT_ID(N'dbo.agent_runs', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.agent_runs (
        id INT IDENTITY(1,1) NOT NULL,
        step_run_id INT NOT NULL,
        backend NVARCHAR(64) NOT NULL,
        role NVARCHAR(64) NOT NULL,
        prompt NVARCHAR(MAX) NOT NULL,
        raw_output NVARCHAR(MAX) NOT NULL,
        parsed_output NVARCHAR(MAX) NULL,
        exit_code INT NULL,
        session_id NVARCHAR(512) NULL,
        active_pid INT NULL,
        started_at NVARCHAR(40) NOT NULL,
        finished_at NVARCHAR(40) NOT NULL,
        CONSTRAINT PK_agent_runs PRIMARY KEY CLUSTERED (id),
        CONSTRAINT FK_agent_runs_step_runs
            FOREIGN KEY (step_run_id) REFERENCES dbo.step_runs (id)
    );
END;

IF OBJECT_ID(N'dbo.workspace_retention', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.workspace_retention (
        workspace NVARCHAR(450) NOT NULL,
        source NVARCHAR(32) NOT NULL,
        external_id NVARCHAR(255) NOT NULL,
        repository_path NVARCHAR(MAX) NOT NULL,
        workspace_root NVARCHAR(MAX) NOT NULL,
        base_branch NVARCHAR(255) NOT NULL,
        branch NVARCHAR(255) NOT NULL,
        outcome NVARCHAR(64) NULL,
        retained_at NVARCHAR(40) NULL,
        last_used_at NVARCHAR(40) NULL,
        retention_days INT NULL,
        pinned INT NOT NULL CONSTRAINT DF_workspace_retention_pinned DEFAULT (0),
        CONSTRAINT PK_workspace_retention PRIMARY KEY CLUSTERED (workspace)
    );
END;

IF OBJECT_ID(N'dbo.events', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.events (
        id INT IDENTITY(1,1) NOT NULL,
        work_item_id INT NOT NULL,
        [type] NVARCHAR(128) NOT NULL,
        payload NVARCHAR(MAX) NOT NULL,
        created_at NVARCHAR(40) NOT NULL,
        CONSTRAINT PK_events PRIMARY KEY CLUSTERED (id),
        CONSTRAINT FK_events_work_items
            FOREIGN KEY (work_item_id) REFERENCES dbo.work_items (id)
    );
END;

IF OBJECT_ID(N'dbo.poll_cursors', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.poll_cursors (
        source NVARCHAR(32) NOT NULL,
        external_id NVARCHAR(255) NOT NULL,
        initialized INT NOT NULL,
        activity_id NVARCHAR(512) NOT NULL,
        updated_at NVARCHAR(40) NOT NULL,
        CONSTRAINT PK_poll_cursors PRIMARY KEY CLUSTERED (source, external_id)
    );
END;

IF OBJECT_ID(N'dbo.bug_followups', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.bug_followups (
        id INT IDENTITY(1,1) NOT NULL,
        work_item_id INT NOT NULL,
        parent_run_id INT NOT NULL,
        issue_key NVARCHAR(255) NOT NULL,
        finding NVARCHAR(MAX) NOT NULL,
        [status] NVARCHAR(64) NOT NULL,
        run_id INT NULL,
        [error] NVARCHAR(MAX) NULL,
        created_at NVARCHAR(40) NOT NULL,
        started_at NVARCHAR(40) NULL,
        finished_at NVARCHAR(40) NULL,
        CONSTRAINT PK_bug_followups PRIMARY KEY CLUSTERED (id),
        CONSTRAINT FK_bug_followups_work_items
            FOREIGN KEY (work_item_id) REFERENCES dbo.work_items (id),
        CONSTRAINT FK_bug_followups_parent_run
            FOREIGN KEY (parent_run_id) REFERENCES dbo.workflow_runs (id),
        CONSTRAINT FK_bug_followups_run
            FOREIGN KEY (run_id) REFERENCES dbo.workflow_runs (id)
    );
END;

IF OBJECT_ID(N'dbo.bug_followups', N'U') IS NOT NULL
   AND NOT EXISTS (
       SELECT 1
       FROM sys.indexes
       WHERE object_id = OBJECT_ID(N'dbo.bug_followups')
         AND name = N'uq_bug_followups_active_issue'
   )
BEGIN
    CREATE UNIQUE NONCLUSTERED INDEX uq_bug_followups_active_issue
        ON dbo.bug_followups (issue_key)
        WHERE [status] IN (N'PENDING', N'RUNNING');
END;
