-- 35 (2.17.0): Das Zertifikat selbst (DER, Base64) je Zertifikat mit privatem Schlüssel auf
-- einem Server, damit es sich ins Zertifikatsinventar übernehmen lässt.

    ALTER TABLE system_certificates ADD COLUMN der TEXT NOT NULL DEFAULT '';
    