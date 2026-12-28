-- 100 (3.67.0): Hash-Kette des Änderungsprotokolls (auditchain.py). Jeder Eintrag bekommt
-- einen Hash über den vorigen; der Schritt nach dieser Migration versiegelt den Bestand.
-- Trigger verbieten Ändern und Löschen. Erlaubt bleiben: den fehlenden Hash einmal setzen und
-- die Aufbewahrung, die nur von vorn bis prune_upto löscht (während pruning = 1). Die Trigger
-- legt der Schritt an (auditchain.TRIGGERS): Ihr Rumpf enthält Semikola.
ALTER TABLE audit_log ADD COLUMN hash TEXT;
CREATE TABLE audit_chain (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    anchor_id   INTEGER NOT NULL DEFAULT 0,
    anchor_hash TEXT    NOT NULL DEFAULT '',
    pruning     INTEGER NOT NULL DEFAULT 0 CHECK (pruning IN (0, 1)),
    prune_upto  INTEGER NOT NULL DEFAULT 0
);
INSERT INTO audit_chain (id) VALUES (1);
