from django.apps import AppConfig


class V2AdminConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.v2admin"
    label = "v2admin"
    verbose_name = "V2 Admin Panel"
