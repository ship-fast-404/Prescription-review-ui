"""Who may open what. An administrator (is_staff) manages; everyone else reviews.

While the installation has no site name, nothing but giving it is possible: the administrator is sent
to the page that asks for it, and a reviewer is told to wait. This is only seen on an installation
that was set up before the site name existed; a new one gets its name at the first start.
"""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import JsonResponse
from django.shortcuts import redirect, render

from .services import site


def reviewer_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if request.user.is_staff:
            return redirect("manage_progress")
        if not site.name():
            return render(request, "review/site_missing.html")
        return view(request, *args, **kwargs)
    return wrapper


def reviewer_required_json(view):
    """For calls made by the page's script: answers with JSON instead of a redirect."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "logged_out", "message": "You are logged out. Log in again; your last saved text is safe."}, status=401)
        if request.user.is_staff:
            return JsonResponse({"error": "forbidden", "message": "Administrators do not edit documents."}, status=403)
        if not site.name():
            return JsonResponse({"error": "no_site", "message": "The administrator has to finish the setup first. Nothing was changed."}, status=409)
        return view(request, *args, **kwargs)
    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_staff:
            return redirect("dashboard")
        if not site.name():
            return redirect("site_name")
        return view(request, *args, **kwargs)
    return wrapper
