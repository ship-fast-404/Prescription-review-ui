from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),            # Django's own admin site, for anything the screens do not cover
    path("", include("review.urls")),
]
