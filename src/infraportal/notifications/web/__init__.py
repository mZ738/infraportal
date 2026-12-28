"""Oberfläche der Benachrichtigungen: Router, die das Portal selbst einhängt (``web.app``).

Die Anwendung hat kein eigenes ``create_app``. ``web.app.create_app`` reicht ihr einen
``NotificationsContext`` (``context.py``) herein und hängt die Router aus ``subscriptions.py``,
``admin.py`` und ``weekly.py`` ein.
"""
