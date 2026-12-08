"""
V2 Admin Panel.

A modern, self-contained admin dashboard served at ``/v2/admin/`` that mirrors
(and extends) what the Django admin does for the library entry/exit system:

- Browse / filter / sort EntryLogs, ExitLogs and Users.
- Rich filtering: by date, by an arbitrary time window on a date (e.g. entries
  between 2pm and 3pm), by person (roll / name), by status / flag / source / os,
  plus free-text search.
- Drill into a single student and see all of their activity.
- Full CRUD: edit and delete any record; create / edit / delete users.

Auth: reuses the existing Django admin session. A staff account (the same one
used for ``/admin/``) is required. The HTML shell is protected with
``staff_member_required``; the JSON API uses DRF SessionAuthentication + an
is_staff permission check and CSRF protection for unsafe methods.
"""

from datetime import datetime, time, timedelta

from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, F, Max, Q
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import status as http_status
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from shared.apps.entries.models import EntryLog, ExitLog
from shared.apps.users.models import User

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500

ENTRY_ORDERING_FIELDS = {
    "created_at",
    "scanned_at",
    "status",
    "entry_flag",
    "source",
    "os",
    "roll",
    "laptop",
    "id",
}
EXIT_ORDERING_FIELDS = {
    "created_at",
    "scanned_at",
    "exit_flag",
    "source",
    "os",
    "roll",
    "laptop",
    "id",
}
USER_ORDERING_FIELDS = {"roll", "name", "entry_count", "exit_count", "last_seen"}

# Ordering aliases -> ORM field
_ORDER_ALIAS = {"roll": "roll_id"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _staff_api(request):
    """SessionAuthentication populates request.user; permission already enforced."""
    return request.user


def _page_params(request):
    try:
        page = max(1, int(request.GET.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(request.GET.get("page_size", DEFAULT_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = DEFAULT_PAGE_SIZE
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    return page, page_size


def _aware(dt):
    """Make a naive datetime aware in the project's current timezone."""
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _parse_time(value):
    """Parse 'HH:MM' or 'HH:MM:SS' into a datetime.time, or None."""
    if not value:
        return None
    value = value.strip()
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    return None


def _resolve_ordering(request, allowed):
    """Return a safe ORM ordering string, defaulting to newest first."""
    raw = (request.GET.get("ordering") or "-created_at").strip()
    desc = raw.startswith("-")
    field = raw[1:] if desc else raw
    if field not in allowed:
        return "-created_at"
    orm_field = _ORDER_ALIAS.get(field, field)
    return f"-{orm_field}" if desc else orm_field


def _apply_log_filters(request, qs, flag_field):
    """
    Shared filtering for EntryLog / ExitLog querysets.

    Supported query params:
      q          free-text (roll / name / laptop)
      roll       exact roll match
      status     EntryLog.status (entries only)
      flag       entry_flag / exit_flag
      source     GATE / WEB / APP ...
      os         android / ios / linux ...
      laptop     has/none  -> whether a laptop value is recorded
      date       YYYY-MM-DD (single day, local tz)
      from_time  HH:MM  (combined with `date` for a window)
      to_time    HH:MM  (combined with `date` for a window)
      start      ISO datetime (inclusive lower bound on created_at)
      end        ISO datetime (exclusive upper bound on created_at)
    """
    tz = timezone.get_current_timezone()

    q = (request.GET.get("q") or "").strip()
    if q:
        qs = qs.filter(
            Q(roll__roll__icontains=q)
            | Q(roll__name__icontains=q)
            | Q(laptop__icontains=q)
        )

    roll = (request.GET.get("roll") or "").strip()
    if roll:
        qs = qs.filter(roll_id=roll)

    if flag_field == "entry" and request.GET.get("status"):
        qs = qs.filter(status=request.GET["status"].strip())

    flag = (request.GET.get("flag") or "").strip()
    if flag:
        if flag_field == "entry":
            qs = qs.filter(entry_flag=flag)
        else:
            qs = qs.filter(exit_flag=flag)

    source = (request.GET.get("source") or "").strip()
    if source:
        qs = qs.filter(source=source)

    os_val = (request.GET.get("os") or "").strip()
    if os_val:
        qs = qs.filter(os=os_val)

    laptop = (request.GET.get("laptop") or "").strip().lower()
    if laptop == "has":
        qs = qs.exclude(Q(laptop__isnull=True) | Q(laptop__exact=""))
    elif laptop == "none":
        qs = qs.filter(Q(laptop__isnull=True) | Q(laptop__exact=""))

    # Date + optional time window --------------------------------------------
    date_str = (request.GET.get("date") or "").strip()
    from_t = _parse_time(request.GET.get("from_time"))
    to_t = _parse_time(request.GET.get("to_time"))

    if date_str:
        day = parse_date(date_str)
        if day is not None:
            window_start = timezone.make_aware(
                datetime.combine(day, from_t or time.min), tz
            )
            if to_t is not None:
                window_end = timezone.make_aware(datetime.combine(day, to_t), tz)
            else:
                # whole day -> up to (but excluding) start of next day
                window_end = timezone.make_aware(
                    datetime.combine(day + timedelta(days=1), time.min), tz
                )
            qs = qs.filter(created_at__gte=window_start, created_at__lt=window_end)

    # Absolute datetime range (overrides nothing; additive) ------------------
    start = request.GET.get("start")
    if start:
        dt = _aware(parse_datetime(start))
        if dt is not None:
            qs = qs.filter(created_at__gte=dt)
    end = request.GET.get("end")
    if end:
        dt = _aware(parse_datetime(end))
        if dt is not None:
            qs = qs.filter(created_at__lt=dt)

    return qs


def _serialize_entry(obj):
    return {
        "id": str(obj.id),
        "roll": obj.roll_id,
        "name": obj.roll.name if obj.roll_id else None,
        "status": obj.status,
        "entry_flag": obj.entry_flag,
        "laptop": obj.laptop,
        "extra": obj.extra,
        "source": obj.source,
        "os": obj.os,
        "device_id": obj.device_id,
        "device_meta": obj.device_meta,
        "created_at": obj.created_at.isoformat() if obj.created_at else None,
        "scanned_at": obj.scanned_at.isoformat() if obj.scanned_at else None,
    }


def _serialize_exit(obj):
    return {
        "id": str(obj.id),
        "roll": obj.roll_id,
        "name": obj.roll.name if obj.roll_id else None,
        "entry_id": str(obj.entry_id_id) if obj.entry_id_id else None,
        "exit_flag": obj.exit_flag,
        "laptop": obj.laptop,
        "extra": obj.extra,
        "source": obj.source,
        "os": obj.os,
        "device_id": obj.device_id,
        "device_meta": obj.device_meta,
        "created_at": obj.created_at.isoformat() if obj.created_at else None,
        "scanned_at": obj.scanned_at.isoformat() if obj.scanned_at else None,
    }


def _paginated(qs, request, serializer):
    page, page_size = _page_params(request)
    count = qs.count()
    num_pages = max(1, (count + page_size - 1) // page_size)
    page = min(page, num_pages)
    offset = (page - 1) * page_size
    results = [serializer(o) for o in qs[offset:offset + page_size]]
    return {
        "results": results,
        "count": count,
        "page": page,
        "page_size": page_size,
        "num_pages": num_pages,
    }


def _apply_datetime_field(obj, field, value):
    """Set a datetime field from an ISO string ('' / None clears it)."""
    if value in (None, ""):
        setattr(obj, field, None)
        return
    dt = _aware(parse_datetime(value))
    if dt is not None:
        setattr(obj, field, dt)


# ---------------------------------------------------------------------------
# HTML shell
# ---------------------------------------------------------------------------

@staff_member_required(login_url="/admin/login/")
def panel(request):
    return render(request, "v2admin/index.html")


# ---------------------------------------------------------------------------
# Meta / stats
# ---------------------------------------------------------------------------

@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def meta(request):
    """Choices + distinct values used to populate filter dropdowns."""
    raw_sources = set(EntryLog.objects.values_list("source", flat=True)) | set(
        ExitLog.objects.values_list("source", flat=True)
    )
    raw_oses = set(EntryLog.objects.values_list("os", flat=True)) | set(
        ExitLog.objects.values_list("os", flat=True)
    )
    sources = sorted(s for s in raw_sources if s)
    oses = sorted(o for o in raw_oses if o)
    return Response({
        "status_choices": [c[0] for c in EntryLog.STATUS_CHOICES],
        "entry_flags": [c[0] for c in EntryLog.ENTRY_FLAG_CHOICES],
        "exit_flags": [c[0] for c in ExitLog.EXIT_FLAG_CHOICES],
        "sources": sources,
        "oses": oses,
        "user": {
            "username": request.user.get_username(),
            "is_superuser": request.user.is_superuser,
        },
    })


@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def stats(request):
    now = timezone.localtime()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return Response({
        "total_users": User.objects.count(),
        "total_entries": EntryLog.objects.count(),
        "total_exits": ExitLog.objects.count(),
        "currently_inside": EntryLog.objects.filter(status="ENTERED").count(),
        "today_entries": EntryLog.objects.filter(created_at__gte=today_start).count(),
        "today_exits": ExitLog.objects.filter(created_at__gte=today_start).count(),
        "timestamp": now.isoformat(),
    })


# ---------------------------------------------------------------------------
# Entries
# ---------------------------------------------------------------------------

@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def entries_list(request):
    qs = EntryLog.objects.select_related("roll")
    qs = _apply_log_filters(request, qs, flag_field="entry")
    qs = qs.order_by(_resolve_ordering(request, ENTRY_ORDERING_FIELDS))
    return Response(_paginated(qs, request, _serialize_entry))


@api_view(["GET", "PATCH", "DELETE"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def entry_detail(request, pk):
    try:
        obj = EntryLog.objects.select_related("roll").get(pk=pk)
    except EntryLog.DoesNotExist:
        return Response({"error": "Entry not found."}, status=http_status.HTTP_404_NOT_FOUND)

    if request.method == "GET":
        return Response(_serialize_entry(obj))

    if request.method == "DELETE":
        obj.delete()
        return Response({"deleted": True})

    data = request.data or {}
    valid_status = {c[0] for c in EntryLog.STATUS_CHOICES}
    valid_flags = {c[0] for c in EntryLog.ENTRY_FLAG_CHOICES}

    if "roll" in data:
        new_roll = (data["roll"] or "").strip()
        if not new_roll:
            return Response({"error": "roll cannot be empty."}, status=400)
        user, _ = User.objects.get_or_create(roll=new_roll)
        obj.roll = user
    if "status" in data:
        if data["status"] not in valid_status:
            return Response({"error": "Invalid status."}, status=400)
        obj.status = data["status"]
    if "entry_flag" in data:
        val = data["entry_flag"] or None
        if val is not None and val not in valid_flags:
            return Response({"error": "Invalid entry_flag."}, status=400)
        obj.entry_flag = val
    if "laptop" in data:
        obj.laptop = data["laptop"] or None
    if "source" in data:
        obj.source = data["source"] or None
    if "os" in data:
        obj.os = data["os"] or None
    if "device_id" in data:
        obj.device_id = data["device_id"] or None
    if "extra" in data:
        obj.extra = data["extra"] if data["extra"] is not None else []
    if "device_meta" in data:
        obj.device_meta = data["device_meta"] if data["device_meta"] is not None else {}
    if "created_at" in data:
        _apply_datetime_field(obj, "created_at", data["created_at"])
    if "scanned_at" in data:
        _apply_datetime_field(obj, "scanned_at", data["scanned_at"])

    obj.save()
    obj = EntryLog.objects.select_related("roll").get(pk=obj.pk)
    return Response(_serialize_entry(obj))


# ---------------------------------------------------------------------------
# Auto-exit configuration (scheduled midnight exit)
# ---------------------------------------------------------------------------

def _valid_exit_window(t):
    """Allowed only in the night window 23:00 .. 05:00 (inclusive)."""
    return t >= time(23, 0) or t <= time(5, 0)


def _serialize_auto_exit(cfg):
    return {
        "enabled": cfg.enabled,
        "run_time": cfg.run_time.strftime("%H:%M"),
        "last_run_at": cfg.last_run_at.isoformat() if cfg.last_run_at else None,
        "last_run_count": cfg.last_run_count,
        "currently_inside": EntryLog.objects.filter(status="ENTERED").count(),
    }


@api_view(["GET", "PATCH"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def auto_exit_config(request):
    from .models import AutoExitConfig

    cfg = AutoExitConfig.get_solo()

    if request.method == "PATCH":
        data = request.data or {}
        if "run_time" in data:
            t = _parse_time(data["run_time"])
            if t is None:
                return Response({"error": "Invalid time. Use HH:MM."}, status=400)
            if not _valid_exit_window(t):
                return Response(
                    {"error": "Auto-exit time must be between 11:00 PM and 5:00 AM."},
                    status=400,
                )
            cfg.run_time = t
        if "enabled" in data:
            new_enabled = bool(data["enabled"])
            # Mark the arm time so a slot that already passed today is not
            # "caught up" the moment the feature is switched on.
            if new_enabled and not cfg.enabled:
                cfg.enabled_at = timezone.now()
            cfg.enabled = new_enabled
        cfg.save()

    return Response(_serialize_auto_exit(cfg))


# ---------------------------------------------------------------------------
# Activity (merged entries + exits)
# ---------------------------------------------------------------------------

@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def activity(request):
    """
    Combined, time-ordered stream of entries and exits in a single response.

    Extra query param:
      types   comma list of 'entry','exit' (default both)

    Ordering is restricted to created_at / scanned_at (chronological), since
    those are the only fields that are meaningful across both record kinds.
    All other filters are the same as the entry/exit list endpoints.
    """
    types = [
        t.strip()
        for t in (request.GET.get("types") or "entry,exit").split(",")
        if t.strip() in ("entry", "exit")
    ]
    if not types:
        types = ["entry", "exit"]

    page, page_size = _page_params(request)

    raw = (request.GET.get("ordering") or "-created_at").strip()
    desc = raw.startswith("-")
    field = raw[1:] if desc else raw
    if field not in ("created_at", "scanned_at"):
        field, desc = "created_at", True
    order = f"-{field}" if desc else field

    # Upper bound of rows needed to satisfy this page after merging.
    need = page * page_size

    entry_count = exit_count = 0
    combined = []

    if "entry" in types:
        eqs = _apply_log_filters(
            request, EntryLog.objects.select_related("roll"), flag_field="entry"
        )
        entry_count = eqs.count()
        for o in eqs.order_by(order)[:need]:
            d = _serialize_entry(o)
            d["type"] = "entry"
            combined.append(d)

    if "exit" in types:
        xqs = _apply_log_filters(
            request,
            ExitLog.objects.select_related("roll", "entry_id"),
            flag_field="exit",
        )
        exit_count = xqs.count()
        for o in xqs.order_by(order)[:need]:
            d = _serialize_exit(o)
            d["type"] = "exit"
            combined.append(d)

    # Merge-sort the two already-sorted slices by the chosen field.
    combined.sort(key=lambda d: d.get(field) or "", reverse=desc)

    count = entry_count + exit_count
    num_pages = max(1, (count + page_size - 1) // page_size)
    page = min(page, num_pages)
    offset = (page - 1) * page_size
    return Response({
        "results": combined[offset:offset + page_size],
        "count": count,
        "entry_count": entry_count,
        "exit_count": exit_count,
        "page": page,
        "page_size": page_size,
        "num_pages": num_pages,
    })


# ---------------------------------------------------------------------------
# Exits
# ---------------------------------------------------------------------------

@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def exits_list(request):
    qs = ExitLog.objects.select_related("roll", "entry_id")
    qs = _apply_log_filters(request, qs, flag_field="exit")
    qs = qs.order_by(_resolve_ordering(request, EXIT_ORDERING_FIELDS))
    return Response(_paginated(qs, request, _serialize_exit))


@api_view(["GET", "PATCH", "DELETE"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def exit_detail(request, pk):
    try:
        obj = ExitLog.objects.select_related("roll", "entry_id").get(pk=pk)
    except ExitLog.DoesNotExist:
        return Response({"error": "Exit not found."}, status=http_status.HTTP_404_NOT_FOUND)

    if request.method == "GET":
        return Response(_serialize_exit(obj))

    if request.method == "DELETE":
        obj.delete()
        return Response({"deleted": True})

    data = request.data or {}
    valid_flags = {c[0] for c in ExitLog.EXIT_FLAG_CHOICES}

    if "roll" in data:
        new_roll = (data["roll"] or "").strip()
        if not new_roll:
            return Response({"error": "roll cannot be empty."}, status=400)
        user, _ = User.objects.get_or_create(roll=new_roll)
        obj.roll = user
    if "entry_id" in data:
        val = data["entry_id"]
        if val in (None, ""):
            obj.entry_id = None
        else:
            try:
                obj.entry_id = EntryLog.objects.get(pk=val)
            except EntryLog.DoesNotExist:
                return Response({"error": "Linked entry not found."}, status=400)
    if "exit_flag" in data:
        if data["exit_flag"] not in valid_flags:
            return Response({"error": "Invalid exit_flag."}, status=400)
        obj.exit_flag = data["exit_flag"]
    if "laptop" in data:
        obj.laptop = data["laptop"] or None
    if "source" in data:
        obj.source = data["source"] or None
    if "os" in data:
        obj.os = data["os"] or None
    if "device_id" in data:
        obj.device_id = data["device_id"] or None
    if "extra" in data:
        obj.extra = data["extra"] if data["extra"] is not None else []
    if "device_meta" in data:
        obj.device_meta = data["device_meta"] if data["device_meta"] is not None else {}
    if "created_at" in data:
        _apply_datetime_field(obj, "created_at", data["created_at"])
    if "scanned_at" in data:
        _apply_datetime_field(obj, "scanned_at", data["scanned_at"])

    obj.save()
    obj = ExitLog.objects.select_related("roll", "entry_id").get(pk=obj.pk)
    return Response(_serialize_exit(obj))


# ---------------------------------------------------------------------------
# Users / students
# ---------------------------------------------------------------------------

def _serialize_user(obj):
    return {
        "roll": obj.roll,
        "name": obj.name,
        "entry_count": getattr(obj, "_entry_count", 0),
        "exit_count": getattr(obj, "_exit_count", 0),
        "last_seen": obj._last_seen.isoformat() if getattr(obj, "_last_seen", None) else None,
    }


@api_view(["GET", "POST"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def users_list(request):
    if request.method == "POST":
        data = request.data or {}
        roll = (data.get("roll") or "").strip()
        if not roll:
            return Response({"error": "roll is required."}, status=400)
        if User.objects.filter(roll=roll).exists():
            return Response({"error": "A user with this roll already exists."}, status=400)
        user = User.objects.create(roll=roll, name=(data.get("name") or None))
        user._entry_count = 0
        user._exit_count = 0
        user._last_seen = None
        return Response(_serialize_user(user), status=http_status.HTTP_201_CREATED)

    qs = User.objects.annotate(
        _entry_count=Count("entry_logs", distinct=True),
        _exit_count=Count("exit_logs", distinct=True),
        _last_seen=Max("entry_logs__created_at"),
    )

    q = (request.GET.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(roll__icontains=q) | Q(name__icontains=q))

    inside = (request.GET.get("inside") or "").strip().lower()
    if inside in ("1", "true", "yes"):
        inside_rolls = EntryLog.objects.filter(status="ENTERED").values_list(
            "roll_id", flat=True
        )
        qs = qs.filter(roll__in=inside_rolls)

    ordering = _resolve_ordering_user(request)
    qs = qs.order_by(*ordering)
    return Response(_paginated(qs, request, _serialize_user))


def _resolve_ordering_user(request):
    raw = (request.GET.get("ordering") or "roll").strip()
    desc = raw.startswith("-")
    field = raw[1:] if desc else raw
    if field not in USER_ORDERING_FIELDS:
        field = "roll"
    orm_map = {
        "entry_count": "_entry_count",
        "exit_count": "_exit_count",
        "last_seen": "_last_seen",
    }
    orm_field = orm_map.get(field, field)
    # Order with NULLs last so never-seen students don't float to the top.
    expr = F(orm_field)
    primary = expr.desc(nulls_last=True) if desc else expr.asc(nulls_last=True)
    # Stable tiebreaker
    return [primary, "roll"] if orm_field != "roll" else [primary]


@api_view(["GET", "PATCH", "DELETE"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAdminUser])
def user_detail(request, roll):
    try:
        user = User.objects.get(pk=roll)
    except User.DoesNotExist:
        return Response({"error": "User not found."}, status=http_status.HTTP_404_NOT_FOUND)

    if request.method == "DELETE":
        user.delete()  # cascades to entry/exit logs
        return Response({"deleted": True})

    if request.method == "PATCH":
        data = request.data or {}
        if "name" in data:
            user.name = data["name"] or None
            user.save(update_fields=["name"])

    entry_count = EntryLog.objects.filter(roll_id=user.roll).count()
    exit_count = ExitLog.objects.filter(roll_id=user.roll).count()
    currently_inside = EntryLog.objects.filter(
        roll_id=user.roll, status="ENTERED"
    ).exists()
    last_entry = (
        EntryLog.objects.filter(roll_id=user.roll).order_by("-created_at").first()
    )
    return Response({
        "roll": user.roll,
        "name": user.name,
        "entry_count": entry_count,
        "exit_count": exit_count,
        "currently_inside": currently_inside,
        "last_seen": last_entry.created_at.isoformat() if last_entry else None,
    })
