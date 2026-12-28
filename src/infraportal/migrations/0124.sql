-- 124: Neuigkeiten des Portals (news.py, web/news.py, docs/neuigkeiten.md). Admins schreiben
-- Beitraege zu einem Thema: topic nennt die Kennung einer Anwendung oder portal fuer das Portal
-- allgemein. published_at ist leer, solange der Beitrag ein Entwurf ist. news_seen haelt je
-- Benutzer fest, wann er die Neuigkeiten zuletzt geoeffnet hat. Spaeter veroeffentlichte
-- Beitraege gelten fuer ihn als neu. Ohne Zeile zaehlt der Zeitpunkt, zu dem das Konto angelegt
-- wurde. Die Datei darf mehrfach laufen: Tabellen und Index nur, wenn sie fehlen.
CREATE TABLE IF NOT EXISTS news_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    published_at TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS news_posts_published ON news_posts (published_at);
CREATE TABLE IF NOT EXISTS news_seen (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    seen_at TEXT NOT NULL
);
