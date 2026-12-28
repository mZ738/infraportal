-- 92 (3.63.0): alert_claim. Wer sich eines Alarms angenommen hat („Ich kümmere mich“), je
-- Fingerabdruck des Alertmanagers. Ohne Zeile kümmert sich niemand. Das ist die Vorgabe für
-- alles Bestehende. Die Zeile verschwindet mit „Abgeben“ oder wenn der Alarm als beendet gilt,
-- also zusammen mit seiner Zeile in alert_begin. Kein Fremdschlüssel auf users: Der Name
-- bleibt lesbar, auch wenn das Konto später gelöscht wird.

    CREATE TABLE alert_claim (
        fingerprint TEXT PRIMARY KEY,
        username    TEXT NOT NULL,
        claimed_at  TEXT NOT NULL
    );
