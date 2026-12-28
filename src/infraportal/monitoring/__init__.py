"""Monitoring mit Alerting (seit 3.0.0): Prometheus und Alertmanager im Lieferumfang.

Das Portal bleibt die einzige Stelle für Ziele und Schwellen. Es stellt seine Daten unter
``/api/v1/monitoring/metrics`` bereit, erzeugt die Konfiguration von Prometheus und Alertmanager
und ist mit der Anwendung „Monitoring“ deren einzige Oberfläche.
"""
