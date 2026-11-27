import hashlib
import logging
import re

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError

from .services import site

User = get_user_model()
log = logging.getLogger("review")
USERNAME_RULE = re.compile(r"^[A-Za-z0-9_-]{2,30}$")
USERNAME_HELP = "2 to 30 letters, digits, - or _. It becomes the name of the reviewer's output folder."


def login_lock_key(username: str) -> str:
    return "login-failures:" + hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest()


def clear_login_lock(username: str) -> None:
    cache.delete(login_lock_key(username))


class LockingAuthenticationForm(AuthenticationForm):
    """The normal login form, plus: the case of the user name does not matter, a wrong password says how
    many tries are left, and repeated wrong passwords lock the user name for a short time."""

    def clean(self):
        typed = (self.cleaned_data.get("username") or "").strip()
        # No two accounts differ only by case (NewAccountForm), so "reviewer1" can only mean "Reviewer1".
        matches = list(User.objects.filter(username__iexact=typed)[:2])
        account = matches[0] if len(matches) == 1 else None
        if account:
            self.cleaned_data["username"] = account.get_username()
        minutes = max(1, settings.LOGIN_LOCK_SECONDS // 60)
        locked = (f"Too many wrong passwords for this user name. Wait {minutes} minutes and try again, "
                  "or ask the administrator to set a new password.")
        key = login_lock_key(typed)
        failures = cache.get(key, 0)
        if failures >= settings.LOGIN_MAX_FAILURES:
            raise ValidationError(locked)
        try:
            cleaned = super().clean()
        except ValidationError as exc:
            if exc.code != "invalid_login":
                raise
            failures += 1
            cache.set(key, failures, settings.LOGIN_LOCK_SECONDS)
            log.warning("login-failed user=%s failures=%d", account.get_username() if account else "(no such user name)", failures)
            left = settings.LOGIN_MAX_FAILURES - failures
            if left <= 0:
                raise ValidationError(locked) from exc
            raise ValidationError(f"Wrong user name or password. {left} more {'try' if left == 1 else 'tries'} "
                                  f"before this user name is locked for {minutes} minutes.") from exc
        cache.delete(key)
        return cleaned


class NewAccountForm(forms.Form):
    """Used for the first administrator and for every reviewer."""
    username = forms.CharField(max_length=30, label="User name", help_text=USERNAME_HELP)
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), label="Password",
                               help_text="At least 8 characters.")
    password_again = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), label="Password again")

    def clean_username(self):
        name = self.cleaned_data["username"].strip()
        if not USERNAME_RULE.match(name):
            raise ValidationError(USERNAME_HELP)
        if User.objects.filter(username__iexact=name).exists():
            raise ValidationError("This user name is already taken.")
        return name

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password"), cleaned.get("password_again")
        if p1 and p2 and p1 != p2:
            self.add_error("password_again", "The two passwords are not the same.")
        elif p1:
            try:
                password_validation.validate_password(p1, User(username=cleaned.get("username") or ""))
            except ValidationError as exc:
                self.add_error("password", exc)
        return cleaned


class SiteNameForm(forms.Form):
    """The site name of this installation. Asked once."""
    site_name = forms.CharField(max_length=40, label="Site name", help_text=site.SITE_HELP)

    def clean_site_name(self):
        try:
            return site.check(self.cleaned_data["site_name"])
        except site.SiteError as exc:
            raise ValidationError(str(exc)) from exc


class SetupForm(SiteNameForm, NewAccountForm):
    """The first start: the site name and the first administrator."""
    field_order = ["site_name", "username", "password", "password_again"]


class SkipLimitForm(forms.Form):
    """The administrator's switch for the skip limit, and its number."""
    on = forms.BooleanField(required=False, label="Limit the number of skipped documents per reviewer")
    number = forms.IntegerField(min_value=1, max_value=999, required=False, label="Skipped documents a reviewer may hold at one time",
                                help_text="A whole number from 1 to 999. It is used only while the limit is on.")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("on") and cleaned.get("number") is None and "number" not in self.errors:
            self.add_error("number", "Give the number of skipped documents to allow.")
        return cleaned


class ResetPasswordForm(forms.Form):
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), label="New password")

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_password(self):
        password = self.cleaned_data["password"]
        password_validation.validate_password(password, self.user)
        return password
