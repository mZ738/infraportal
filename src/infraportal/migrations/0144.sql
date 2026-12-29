-- 144: Rueckmeldung zu AD-Auftraegen und Angaben zu Konten beobachteter Gruppen.
-- ad_order_checks (adperm/verify.py): Domaene des Auftrags und ob das AD ihn schon zeigt. Eigene
-- Tabelle statt Spalten an ad_orders, damit die Migration wiederholbar bleibt. Ueber den
-- Fremdschluessel folgt sie dem Team des Auftrags (teamscope.py).
CREATE TABLE IF NOT EXISTS ad_order_checks (
    order_id   INTEGER PRIMARY KEY REFERENCES ad_orders(id) ON DELETE CASCADE,
    domain     TEXT NOT NULL DEFAULT '',
    checked_at TEXT,
    done_at    TEXT,
    problem    TEXT NOT NULL DEFAULT ''
);
