-- 16 (1.29.0): Feld Anwendung an Zertifikaten und Servern, z. B. eine SAP-SID.

    ALTER TABLE certificates ADD COLUMN applications TEXT NOT NULL DEFAULT '';
    ALTER TABLE servers ADD COLUMN applications TEXT NOT NULL DEFAULT '';
    