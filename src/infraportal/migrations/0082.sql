-- 82 (3.58.0): Beschreibung je startbarem Automic-Objekt (docs/automic.md). Die Freigabeliste
-- bleibt eine Einstellung; hier steht nur der Text dazu, gepflegt von Admins auf „Starten“.
-- name in Großbuchstaben wie in der Freigabeliste.

    CREATE TABLE automic_start_descriptions (
        name        TEXT PRIMARY KEY,
        description TEXT NOT NULL,
        updated_by  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
