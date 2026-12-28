"""Datenzugriff des Firewall-Managements, nach Bereichen geteilt.

``servers.py``, ``rules.py`` und ``rule_tickets.py`` enthalten je einen Teil der Klasse
``Repository`` (``firewall/repository.py``), ``_rows.py`` die gemeinsamen SQL-Bausteine und
Umwandlungen. Andere Anwendungen lesen die Tabelle ``servers`` über ``firewall/queries.py``.
"""
