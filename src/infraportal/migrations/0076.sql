-- 76 (3.52.0): Anwendung Dokumentation. Die Dokumente selbst
-- liegen als Dateien auf der Freigabe; docs gibt jedem eine feste Nummer und hält, was nicht in
-- der Datei steht. path ist der Pfad ab dem eingestellten Ordner mit "/", team der oberste
-- Ordner. digest, size und modified_at sind der zuletzt gesehene Stand der Datei: Verschwindet
-- ein Pfad und taucht derselbe Inhalt an anderer Stelle auf, zieht die Nummer mit.
-- missing_since: Die Datei fehlt seit diesem Zeitpunkt. archived_at: aus Baum und Suche
-- genommen. owner_id und review_until: zuständige Person und "geprüft bis" (Pflicht für
-- Dokumente, leer = noch zuzuordnen); review_task_id ist die Aufgabe zur fälligen Prüfung.
-- status: entwurf, ungeprueft, geprueft. tags: Schlagwörter, mit Komma getrennt.
-- folded_name: Pfad, Titel und Schlagwörter ohne Groß und Klein, für die Suche.
-- doc_links: die #-Verweise aus dem Text eines Markdown-Dokuments (kind = Teil zwischen # und
-- Nummer). doc_versions: wer welchen Stand über das Portal gespeichert hat und warum.
-- doc_folders: Einstellungen je Ordner, leer oder NULL = vom Ordner darüber übernehmen.
-- template ist der Pfad der Standardvorlage für neue Dokumente, review_months der Abstand
-- bis zur nächsten Prüfung, approval: Änderungen gibt die Leitung frei.
-- doc_changes: Änderungsanträge (der ganze vorgeschlagene Text). doc_feedback: gemeldete
-- Fehler. doc_votes: "hilfreich?", eine Stimme je Person. doc_watchers: wer ein Dokument
-- beobachtet und wann er es zuletzt gesehen hat. doc_texts: der Text eines Dokuments für
-- die Suche, gelesen aus dem Stand digest; folded ist derselbe Text ohne Groß und Klein.
-- doc_images: der aus einem Bild erkannte Text (Texterkennung), je Pfad; size und
-- modified_at nennen den Stand der Datei, der erkannt wurde. Ein Bild ist kein Dokument.

    CREATE TABLE docs (
        id             INTEGER PRIMARY KEY,
        team           TEXT    NOT NULL CHECK (team <> ''),
        path           TEXT    NOT NULL,
        title          TEXT    NOT NULL,
        folded_name    TEXT    NOT NULL DEFAULT '',
        digest         TEXT    NOT NULL DEFAULT '',
        size           INTEGER NOT NULL DEFAULT 0,
        modified_at    TEXT,
        status         TEXT    NOT NULL DEFAULT 'ungeprueft'
                       CHECK (status IN ('entwurf', 'ungeprueft', 'geprueft')),
        owner_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
        review_until   TEXT,
        reviewed_at    TEXT,
        reviewed_by    TEXT    NOT NULL DEFAULT '',
        review_task_id INTEGER,
        tags           TEXT    NOT NULL DEFAULT '',
        archived_at    TEXT,
        missing_since  TEXT,
        created_at     TEXT    NOT NULL,
        updated_at     TEXT    NOT NULL
    );
    CREATE INDEX idx_docs_team ON docs(team COLLATE NOCASE, path COLLATE NOCASE);
    CREATE INDEX idx_docs_digest ON docs(digest);
    CREATE INDEX idx_docs_review ON docs(review_until);
    CREATE TABLE doc_links (
        doc_id    INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
        kind      TEXT    NOT NULL,
        target_id INTEGER NOT NULL,
        PRIMARY KEY (doc_id, kind, target_id)
    );
    CREATE INDEX idx_doc_links_target ON doc_links(kind, target_id);
    CREATE TABLE doc_versions (
        id         INTEGER PRIMARY KEY,
        doc_id     INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
        name       TEXT    NOT NULL,
        author     TEXT    NOT NULL DEFAULT '',
        comment    TEXT    NOT NULL DEFAULT '',
        created_at TEXT    NOT NULL
    );
    CREATE INDEX idx_doc_versions_doc ON doc_versions(doc_id, id);
    CREATE TABLE doc_folders (
        id            INTEGER PRIMARY KEY,
        team          TEXT    NOT NULL CHECK (team <> ''),
        path          TEXT    NOT NULL COLLATE NOCASE UNIQUE,
        template      TEXT    NOT NULL DEFAULT '',
        review_months INTEGER CHECK (review_months IS NULL OR review_months BETWEEN 1 AND 60),
        approval      INTEGER CHECK (approval IS NULL OR approval IN (0, 1)),
        updated_by    TEXT    NOT NULL DEFAULT '',
        updated_at    TEXT    NOT NULL
    );
    CREATE TABLE doc_changes (
        id            INTEGER PRIMARY KEY,
        doc_id        INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
        author        TEXT    NOT NULL,
        author_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
        base_digest   TEXT    NOT NULL DEFAULT '',
        text          TEXT    NOT NULL,
        comment       TEXT    NOT NULL DEFAULT '',
        status        TEXT    NOT NULL DEFAULT 'offen'
                      CHECK (status IN ('offen', 'angenommen', 'abgelehnt', 'zurueckgezogen')),
        created_at    TEXT    NOT NULL,
        decided_by    TEXT    NOT NULL DEFAULT '',
        decided_at    TEXT,
        decision_note TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_doc_changes_doc ON doc_changes(doc_id, status);
    CREATE TABLE doc_feedback (
        id          INTEGER PRIMARY KEY,
        doc_id      INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
        author      TEXT    NOT NULL,
        text        TEXT    NOT NULL CHECK (text <> ''),
        created_at  TEXT    NOT NULL,
        closed_at   TEXT,
        closed_by   TEXT    NOT NULL DEFAULT '',
        closed_note TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_doc_feedback_doc ON doc_feedback(doc_id, closed_at);
    CREATE TABLE doc_votes (
        doc_id   INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
        user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        helpful  INTEGER NOT NULL CHECK (helpful IN (0, 1)),
        voted_at TEXT    NOT NULL,
        PRIMARY KEY (doc_id, user_id)
    );
    CREATE TABLE doc_watchers (
        doc_id     INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
        user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TEXT    NOT NULL,
        seen_at    TEXT    NOT NULL,
        PRIMARY KEY (doc_id, user_id)
    );
    CREATE INDEX idx_doc_watchers_user ON doc_watchers(user_id);
    CREATE TABLE doc_texts (
        doc_id       INTEGER PRIMARY KEY REFERENCES docs(id) ON DELETE CASCADE,
        digest       TEXT    NOT NULL,
        source       TEXT    NOT NULL DEFAULT '',
        text         TEXT    NOT NULL DEFAULT '',
        folded       TEXT    NOT NULL DEFAULT '',
        problem      TEXT    NOT NULL DEFAULT '',
        extracted_at TEXT    NOT NULL
    );
    CREATE TABLE doc_images (
        id            INTEGER PRIMARY KEY,
        team          TEXT    NOT NULL CHECK (team <> ''),
        path          TEXT    NOT NULL UNIQUE COLLATE NOCASE,
        size          INTEGER NOT NULL DEFAULT 0,
        modified_at   TEXT,
        text          TEXT    NOT NULL DEFAULT '',
        folded        TEXT    NOT NULL DEFAULT '',
        problem       TEXT    NOT NULL DEFAULT '',
        recognized_at TEXT    NOT NULL
    );
    CREATE INDEX idx_doc_images_team ON doc_images(team);
