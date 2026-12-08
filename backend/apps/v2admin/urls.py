from django.urls import path

from . import views

app_name = "v2admin"

urlpatterns = [
    # SPA shell (staff-login protected)
    path("", views.panel, name="panel"),

    # JSON API
    path("api/meta/", views.meta, name="meta"),
    path("api/stats/", views.stats, name="stats"),
    path("api/auto-exit/", views.auto_exit_config, name="auto_exit_config"),

    path("api/activity/", views.activity, name="activity"),

    path("api/entries/", views.entries_list, name="entries_list"),
    path("api/entries/<uuid:pk>/", views.entry_detail, name="entry_detail"),

    path("api/exits/", views.exits_list, name="exits_list"),
    path("api/exits/<uuid:pk>/", views.exit_detail, name="exit_detail"),

    path("api/users/", views.users_list, name="users_list"),
    path("api/users/<str:roll>/", views.user_detail, name="user_detail"),
]
