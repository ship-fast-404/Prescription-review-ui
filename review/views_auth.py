"""Login, first-run setup and the page that sends each person to their own screen."""
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.decorators.cache import never_cache

from django.contrib.auth.views import redirect_to_login
from django.db import transaction

from .forms import LockingAuthenticationForm, NewAccountForm, SetupForm, SiteNameForm
from .models import Event
from .services import site

User = get_user_model()
log = logging.getLogger("review")


def home(request):
    if not User.objects.exists():
        return redirect("setup")
    if not request.user.is_authenticated:
        return redirect("login")
    return redirect("manage_progress" if request.user.is_staff else "dashboard")


@never_cache
def setup(request):
    """Gives the installation its site name and creates the first administrator. Works only while no
    account exists."""
    if User.objects.exists():
        return redirect("login")
    named = bool(site.name())                           # true only if every account was deleted afterwards
    form = (NewAccountForm if named else SetupForm)(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():                  # the name and the account, together or not at all
                if User.objects.exists():               # someone else finished the setup a moment ago
                    return redirect("login")
                user = User.objects.create_superuser(username=form.cleaned_data["username"], password=form.cleaned_data["password"])
                Event.objects.create(user=user, action="setup", detail="first administrator created")
                if not named:
                    site.set_name(form.cleaned_data["site_name"], user)
        except site.SiteError as exc:
            form.add_error("site_name", str(exc))
        else:
            login(request, user)
            messages.success(request, f"Site '{site.name()}' set up and administrator account created. "
                                      "Next: load the data and create reviewer accounts.")
            return redirect("manage_load")
    return render(request, "review/setup.html", {"form": form})


@never_cache
def site_name(request):
    """Asks the administrator for the site name. Only an installation that was set up before the site
    name existed ever shows this page; it works once."""
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if site.name() or not request.user.is_staff:
        return redirect("home")
    form = SiteNameForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            result = site.set_name(form.cleaned_data["site_name"], request.user)
        except site.SiteError as exc:
            form.add_error("site_name", str(exc))
        else:
            text = f"Site name '{site.name()}' set."
            if result["moved"]:
                text += f" {result['moved']} existing document folder(s) moved into output/{site.name()}/; their content was not changed."
            messages.success(request, text)
            for line in result["problems"]:
                messages.error(request, "Needs a look: " + line)
            return redirect("home")
    return render(request, "review/site_name.html", {"form": form, "output_dir": str(settings.OUTPUT_DIR)})


class Login(LoginView):
    template_name = "registration/login.html"
    authentication_form = LockingAuthenticationForm
    redirect_authenticated_user = True

    def dispatch(self, request, *args, **kwargs):
        if not User.objects.exists():
            return redirect("setup")
        return super().dispatch(request, *args, **kwargs)

    def get_default_redirect_url(self):
        return str(reverse_lazy("home"))


class ChangePassword(PasswordChangeView):
    """A signed-in person changes their own password. The result is always said in a message at the top."""
    template_name = "registration/password_change.html"
    success_url = reverse_lazy("home")

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.fields["old_password"].label = "Current password"
        form.fields["new_password1"].help_text = "At least 8 characters."
        form.fields["new_password2"].label = "New password again"
        form.fields["new_password2"].help_text = ""
        return form

    def form_valid(self, form):
        response = super().form_valid(form)
        name = self.request.user.get_username()
        Event.objects.create(user=self.request.user, action="password-change", detail=name)
        log.info("password-change user=%s", name)
        messages.success(self.request, f"The password of '{name}' was changed. Use the new password the next time you sign in.")
        return response

    # Why a change was refused, in plain words. Keyed by Django's error codes.
    REASONS = {
        "password_incorrect": "the current password you typed is not right",
        "password_mismatch": "the two new passwords are not the same",
        "password_too_short": "the new password has fewer than 8 characters",
        "required": "a field was left empty",
    }

    def form_invalid(self, form):
        errors = [e for field_errors in form.errors.as_data().values() for e in field_errors]
        codes = list(dict.fromkeys(e.code or "other" for e in errors))
        reasons = [self.REASONS.get(e.code) or " ".join(e.messages) for e in errors]
        reasons = list(dict.fromkeys(reasons))
        log.info("password-change-refused user=%s reason=%s", self.request.user.get_username(), ",".join(codes))   # codes only
        messages.error(self.request, "Your password was NOT changed, because " + "; and ".join(reasons)
                       + ". Your current password still works.")
        return super().form_invalid(form)
