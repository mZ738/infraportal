-- 25: Patch-Stand (2.1.0). Seit wann eine Revision je Build bekannt ist: Erst nach der Karenz
-- gilt ein Server mit niedrigerer Revision als „Patchday fehlt“. Der Bestand zählt ab der
-- letzten Meldung, die diese Revision trug.

    CREATE TABLE os_revisions (
        build       TEXT NOT NULL,
        revision    TEXT NOT NULL,
        first_seen  TEXT NOT NULL,
        PRIMARY KEY (build, revision)
    );
    INSERT INTO os_revisions (build, revision, first_seen)
        SELECT os_build, os_revision, MIN(last_report_at) FROM systems
        WHERE os_build <> '' AND os_revision <> '' GROUP BY os_build, os_revision;
    