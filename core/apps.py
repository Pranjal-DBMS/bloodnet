from django.apps import AppConfig
from django.contrib.auth.signals import user_logged_in


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from .idle import start_idle_timer

        user_logged_in.connect(start_idle_timer)
