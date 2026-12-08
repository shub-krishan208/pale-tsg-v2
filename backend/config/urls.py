
from django.contrib import admin
from django.urls import path, include

urlpatterns = [
    path('admin/', admin.site.urls),
    path('v2/admin/', include('apps.v2admin.urls')),
    path('api/entries/', include('apps.entries.urls')),
    path('api/sync/', include('apps.sync.urls')),
    path('dashboard/', include('apps.dashboard.urls')),
]