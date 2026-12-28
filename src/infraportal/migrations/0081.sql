-- 81 (3.58.0): Name des Benutzers in Azure DevOps (docs/tickets.md). Wer hier einen hat,
-- ist in der Anwendung Tickets unter „Zugewiesen an“ wählbar; leer = nicht wählbar.

    ALTER TABLE users ADD COLUMN azdo_name TEXT NOT NULL DEFAULT '';
