-- 107 (3.69.0): Soll je Software-Produkt (software/required.py). Ein Produkt gehört auf einen
-- Windows-Server, wenn required_all gesetzt ist, sein Sachgebiet in required_teams steht oder eines
-- seiner Produkte in required_products (Listen „A, B“ wie lists.py).
ALTER TABLE software_products ADD COLUMN required_all INTEGER NOT NULL DEFAULT 0 CHECK (required_all IN (0, 1));
ALTER TABLE software_products ADD COLUMN required_teams TEXT NOT NULL DEFAULT '';
ALTER TABLE software_products ADD COLUMN required_products TEXT NOT NULL DEFAULT '';
