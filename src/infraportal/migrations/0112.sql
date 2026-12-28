-- 112 (3.72.0): Laufzeiten im Inventar (PHP, Java, .NET).
-- system_runtimes: je Server die gefundenen Laufzeiten. product = php, java, dotnet oder
-- dotnet-framework. cycle = Zweig (8.2, 17, 8.0), version = genaue Version, vendor = Hersteller
-- bzw. Build, path = Installationspfad, origin = distro, repo, msi, zip, os oder unknown,
-- source = woher die Angabe stammt, in_use = wodurch genutzt (iis, fpm, mod_php, service,
-- process, mehrere mit Komma) oder leer, used_by = wer sie nutzt (z. B. IIS-Sites).
-- first_seen bleibt ueber die Abfragen stehen, last_seen ist die letzte Abfrage, die die
-- Laufzeit gelesen hat. Liest eine Abfrage die Laufzeiten nicht, bleiben die Zeilen stehen.
-- system_runtime_scans: wann die Laufzeiten eines Servers zuletzt gelesen wurden. Ohne Zeile
-- gilt „nicht gelesen“. containers nennt Docker oder Podman, deren Inhalt das Portal nicht liest.
-- runtime_cleared: Befund „Laufzeit ohne Support“ je Server und Zweig als geklaert markiert
-- (wie check_cleared; dessen Bedingung an kind laesst keine weitere Art zu). state ist der
-- Stand beim Markieren (ending oder ended): Wer vor dem Ende markiert, wird nach dem Ende
-- erneut gemeldet.
-- Alles mit IF NOT EXISTS: Die Migration darf ein zweites Mal laufen.

    CREATE TABLE IF NOT EXISTS system_runtimes (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        system_id  INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        product    TEXT    NOT NULL,
        cycle      TEXT    NOT NULL DEFAULT '',
        version    TEXT    NOT NULL DEFAULT '',
        vendor     TEXT    NOT NULL DEFAULT '',
        path       TEXT    NOT NULL DEFAULT '',
        origin     TEXT    NOT NULL DEFAULT 'unknown',
        source     TEXT    NOT NULL DEFAULT '',
        in_use     TEXT    NOT NULL DEFAULT '',
        used_by    TEXT    NOT NULL DEFAULT '',
        first_seen TEXT    NOT NULL,
        last_seen  TEXT    NOT NULL,
        UNIQUE (system_id, product, cycle, version, path)
    );

    CREATE INDEX IF NOT EXISTS system_runtimes_product ON system_runtimes (product, cycle);

    CREATE TABLE IF NOT EXISTS system_runtime_scans (
        system_id  INTEGER PRIMARY KEY REFERENCES systems(id) ON DELETE CASCADE,
        scanned_at TEXT    NOT NULL,
        containers TEXT    NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS runtime_cleared (
        system_id INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        product   TEXT    NOT NULL,
        cycle     TEXT    NOT NULL,
        state     TEXT    NOT NULL CHECK (state IN ('ending', 'ended')),
        reason    TEXT    NOT NULL DEFAULT '',
        set_at    TEXT    NOT NULL,
        set_by    TEXT    NOT NULL,
        PRIMARY KEY (system_id, product, cycle)
    );
