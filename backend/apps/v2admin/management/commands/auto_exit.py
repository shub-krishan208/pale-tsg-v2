"""
Backend scheduled auto-exit.

Closes every still-ENTERED entry by creating an AUTO_EXIT ExitLog and setting
the entry to EXITED, so nobody is left "inside the library". This is the
backend-side counterpart of the gate's ``auto_exit_midnight`` utility, but it
is driven by the control panel's AutoExitConfig (enabled flag + run_time).

Usage:
    python manage.py auto_exit --run      # exit everyone still inside, now
    python manage.py auto_exit --loop     # scheduler: run daily at the configured time
    python manage.py auto_exit            # evaluate the schedule once (for cron)
    python manage.py auto_exit --run --dry-run
"""

import time as _time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from shared.apps.entries.models import EntryLog, ExitLog

# How long after the scheduled minute the job may still fire (covers brief
# restarts / loop tick granularity) before giving up until the next day.
GRACE = timedelta(minutes=30)


def perform_auto_exit(trigger="manual"):
    """Exit all currently-ENTERED entries. Returns the number closed."""
    now = timezone.now()
    count = 0
    with transaction.atomic():
        entries = (
            EntryLog.objects.select_related("roll")
            .filter(status="ENTERED")
            .select_for_update()
        )
        for entry in entries:
            ExitLog.objects.create(
                roll=entry.roll,
                entry_id=entry,
                exit_flag="AUTO_EXIT",
                laptop=entry.laptop,
                extra=entry.extra or [],
                source="SYSTEM",
                scanned_at=now,
                device_meta={"source": "auto_exit", "trigger": trigger, "closedAt": now.isoformat()},
            )
            entry.status = "EXITED"
            entry.scanned_at = entry.scanned_at or now
            entry.save(update_fields=["status", "scanned_at"])
            count += 1
    return count


class Command(BaseCommand):
    help = "Close still-ENTERED entries as AUTO_EXIT (scheduled from the control panel)."

    def add_arguments(self, parser):
        parser.add_argument("--run", action="store_true", help="Exit everyone inside right now, ignoring the schedule.")
        parser.add_argument("--loop", action="store_true", help="Run forever, firing once per day at the configured time.")
        parser.add_argument("--interval", type=int, default=60, help="Seconds between schedule checks in --loop (default 60).")
        parser.add_argument("--dry-run", action="store_true", help="With --run, only report how many would be closed.")

    def handle(self, *args, **opts):
        if opts["run"]:
            if opts["dry_run"]:
                n = EntryLog.objects.filter(status="ENTERED").count()
                self.stdout.write(f"auto_exit: DRY RUN — would close {n} entries.")
                return
            n = perform_auto_exit(trigger="manual")
            self.stdout.write(f"auto_exit: closed {n} entries (AUTO_EXIT).")
            return

        if opts["loop"]:
            interval = max(10, opts["interval"])
            self.stdout.write(f"auto_exit: scheduler started (checking every {interval}s).")
            while True:
                try:
                    self._evaluate()
                except Exception as e:  # keep the loop alive
                    self.stderr.write(f"auto_exit: evaluate error: {e}")
                _time.sleep(interval)

        # No flag: evaluate the schedule once (useful from cron).
        self._evaluate()

    def _evaluate(self):
        # Imported lazily so the command module loads even mid-migration.
        from apps.v2admin.models import AutoExitConfig

        cfg = AutoExitConfig.get_solo()
        if not cfg.enabled:
            return

        now = timezone.localtime()  # project tz (Asia/Kolkata)
        sched = now.replace(hour=cfg.run_time.hour, minute=cfg.run_time.minute, second=0, microsecond=0)

        # Only inside the [sched, sched+GRACE) window for today.
        if not (sched <= now < sched + GRACE):
            return
        # Already ran during (or after) today's slot?
        if cfg.last_run_at and cfg.last_run_at >= sched:
            return
        # Armed during/after today's slot -> wait for the next day.
        if cfg.enabled_at and cfg.enabled_at >= sched:
            return

        count = perform_auto_exit(trigger="scheduled")
        cfg.last_run_at = timezone.now()
        cfg.last_run_count = count
        cfg.save(update_fields=["last_run_at", "last_run_count"])
        self.stdout.write(f"auto_exit: scheduled run closed {count} entries at {now.isoformat()}.")
