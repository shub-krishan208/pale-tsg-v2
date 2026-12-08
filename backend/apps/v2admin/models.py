from datetime import time

from django.db import models


class AutoExitConfig(models.Model):
    """
    Singleton configuration (pk=1) for the scheduled midnight auto-exit.

    When ``enabled``, a background scheduler (the ``auto_exit --loop`` command)
    closes every still-ENTERED entry once per day at ``run_time`` (IST), marking
    them EXITED with an AUTO_EXIT ExitLog, so nobody is left "inside".
    """

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    enabled = models.BooleanField(default=False)
    # Only meaningful between 23:00 and 05:00 (validated at the API layer).
    run_time = models.TimeField(default=time(0, 30))
    # Set when the feature is switched on, so a slot that already passed today
    # is not "caught up" on the same day.
    enabled_at = models.DateTimeField(null=True, blank=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_run_count = models.IntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "v2admin_auto_exit_config"
        verbose_name = "Auto-exit configuration"

    def __str__(self):
        return f"AutoExitConfig(enabled={self.enabled}, run_time={self.run_time})"

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(id=1)
        return obj
