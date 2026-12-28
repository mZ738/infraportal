-- 86 (3.60.0): CPU- und Speicherauslastung je Server (systems/load.py). Eine Zeile je Server mit
-- dem letzten Stand; den Verlauf hält Prometheus.
-- cpu_idle, cpu_total: Zähler seit dem Start des Servers aus dem letzten Lauf (Leerlaufzeit aller
-- Prozessoren und die Zeit dazu, Einheit je Betriebssystem), counter_at: wann sie gelesen wurden.
-- cpu_ratio: mittlere Auslastung (0 bis 1) zwischen den letzten beiden Läufen über
-- cpu_window_seconds; NULL nach dem ersten Lauf, nach einem Neustart oder nach zu langer Pause.
-- memory_*: Arbeitsspeicher in Byte beim letzten Lauf. checked_at: letzter Lauf mit einem Wert.
-- off = 1: Auslastung dieses Servers löst keinen Alarm aus. cpu_warn .. memory_critical: eigene
-- Schwellen in Prozent, NULL = Vorgabe aus den Einstellungen des Monitorings.

    CREATE TABLE system_load (
        system_id          INTEGER PRIMARY KEY REFERENCES systems(id) ON DELETE CASCADE,
        cpu_idle           INTEGER,
        cpu_total          INTEGER,
        counter_at         TEXT,
        cpu_ratio          REAL,
        cpu_window_seconds INTEGER,
        memory_total       INTEGER,
        memory_available   INTEGER,
        checked_at         TEXT,
        off                INTEGER NOT NULL DEFAULT 0,
        cpu_warn           INTEGER,
        cpu_critical       INTEGER,
        memory_warn        INTEGER,
        memory_critical    INTEGER
    );
