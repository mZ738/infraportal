-- 96 (3.65.0): Aufgaben „blockiert“. Eine offene oder laufende Aufgabe kann blockiert sein: mit
-- einem Grund (Pflicht, leer = nicht blockiert) und wahlweise Aufgaben, von denen sie abhängt.
-- Sind alle diese erledigt, hebt das Portal die Blockade selbst auf (tasks/repository.py).
ALTER TABLE tasks ADD COLUMN blocked_reason TEXT NOT NULL DEFAULT '';
CREATE TABLE task_blockers (
    task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    blocker_id  INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, blocker_id),
    CHECK (task_id <> blocker_id)
);
CREATE INDEX idx_task_blockers_blocker ON task_blockers(blocker_id);
