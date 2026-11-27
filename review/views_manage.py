"""The administrator's screens: load data, progress, reviewers. No screen here assigns or edits a document.

The one thing the administrator can do to a document is reset a skipped one: it goes back to the pool,
and the application hands it to another reviewer.
"""
import logging
import os
import subprocess
import sys

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from .decorators import admin_required
from .forms import NewAccountForm, ResetPasswordForm, SkipLimitForm, clear_login_lock
from .models import Document, DocumentReset, Event, Installation
from .services import loader, output, workflow

User = get_user_model()
log = logging.getLogger("review")
S = Document.Status
PREVIEW_ROWS = 200


def ago(moment) -> str:
    """'just now', '5 minutes ago', '3 hours ago', '2 days ago'."""
    if moment is None:
        return "never"
    seconds = max(0, (timezone.now() - moment).total_seconds())
    if seconds < 60:
        return "just now"
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {name}{'s' if n != 1 else ''} ago"


def _open_in_file_manager(path) -> bool:
    """Opens the folder on this computer's desktop. The path is fixed by the application, never typed."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))                              # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, AttributeError):
        return False


@admin_required
@require_http_methods(["GET", "POST"])
def load_data(request):
    folder = str(settings.INPUT_DIR)
    result, loaded = None, None
    if request.method == "POST":
        action = request.POST.get("action")
        folder = request.POST.get("folder", "").strip() or folder
        if action == "open":
            if not _open_in_file_manager(settings.INPUT_DIR):
                messages.error(request, f"The folder could not be opened from here. Open it yourself: {settings.INPUT_DIR}")
        elif action == "load":
            result = loader.load(folder, request.user)
            if not result.error:
                loaded = len(result.new)
                if loaded:
                    messages.success(request, f"{loaded} document{'s' if loaded != 1 else ''} loaded into the pool.")
                else:
                    messages.info(request, "Nothing new to load: 0 documents added.")
                result = loader.scan(folder)              # show the folder as it stands now
        else:
            result = loader.scan(folder)
    context = {"nav": "load", "folder": folder, "default_folder": str(settings.INPUT_DIR), "result": result, "loaded": loaded,
               "total": Document.objects.count()}
    if result and not result.error:
        context.update({"n_new": result.count(loader.NEW), "n_loaded": result.count(loader.LOADED),
                        "n_problems": result.count(loader.PROBLEM), "n_all": len(result.entries),
                        "rows": (result.problems + [e for e in result.entries if e.state != loader.PROBLEM])[:PREVIEW_ROWS],
                        "more": max(0, len(result.entries) - PREVIEW_ROWS)})
    return render(request, "review/manage_load.html", context)


@admin_required
def progress(request):
    totals = Document.objects.aggregate(
        loaded=Count("id"), submitted=Count("id", filter=Q(status=S.SUBMITTED)),
        in_progress=Count("id", filter=Q(status=S.IN_PROGRESS)), unassigned=Count("id", filter=Q(status=S.UNASSIGNED)))
    reviewers = []
    for user in User.objects.filter(is_staff=False).order_by("username"):
        docs = Document.objects.filter(owner=user)
        current = docs.filter(status=S.IN_PROGRESS, skipped_at__isnull=True).first()
        last_saved = docs.aggregate(m=Max("draft__saved_at"))["m"]
        last_active = max([t for t in (last_saved, user.last_login) if t], default=None)
        submitted = docs.filter(status=S.SUBMITTED).count()
        reviewers.append({
            "user": user, "submitted": submitted, "current": current,
            "skipped": docs.filter(status=S.IN_PROGRESS, skipped_at__isnull=False).count(),
            "folder": f"{output.reviewer_folder_name(user)}/", "in_folder": output.count_documents(user),
            "unfinished_in_folder": output.count_unfinished(user),
            "last_active": ago(last_active),
            "percent": round(100 * submitted / totals["loaded"]) if totals["loaded"] else 0,
        })
    unfinished = list(Document.objects.filter(status=S.IN_PROGRESS).select_related("owner", "draft")
                      .prefetch_related("resets__reviewer").order_by("owner__username", "sort_key"))
    for d in unfinished:
        d.saved_ago = ago(d.draft.saved_at)
        d.reset_from = ", ".join(r.reviewer.get_username() for r in d.resets.all())
    # documents that were reset and that nobody has taken yet
    active = set(User.objects.filter(is_staff=False, is_active=True).values_list("pk", flat=True))
    waiting = list(Document.objects.filter(status=S.UNASSIGNED, resets__isnull=False).distinct()
                   .prefetch_related("resets__reviewer").order_by("sort_key"))
    for d in waiting:
        resets = list(d.resets.all())
        d.reset_from = ", ".join(r.reviewer.get_username() for r in resets)
        d.reset_ago = ago(max(r.at for r in resets))
        d.nobody_left = not (active - {r.reviewer_id for r in resets})
    return render(request, "review/manage_progress.html", {
        "nav": "progress", "totals": totals, "reviewers": reviewers, "unfinished": unfinished, "waiting": waiting,
        "output_dir": str(output.site_dir()), "set_aside_dir": str(settings.SET_ASIDE_DIR),
        "mismatch": any(r["submitted"] != r["in_folder"] for r in reviewers)})


@admin_required
@require_POST
def document_reset(request, pk):
    """Takes a skipped document back from its reviewer, so that another reviewer gets it."""
    try:
        record = workflow.reset_document(request.user, pk)
    except workflow.WorkflowError as exc:
        messages.error(request, str(exc))
    else:
        doc_id, name = record.document.doc_id, record.reviewer.get_username()
        text = (f"{doc_id} was taken back from '{name}' and is unassigned again. The next reviewer who asks for a "
                f"document gets it; '{name}' will not be given it again.")
        if record.kept_dir:
            text += f" The unfinished text of '{name}' was moved to {record.kept_dir}."
        messages.success(request, text)
    return redirect("manage_progress")


@admin_required
@require_http_methods(["GET", "POST"])
def app_settings(request):
    """What the administrator can switch: for now, the limit on skipped documents."""
    row = Installation.objects.get()
    form = SkipLimitForm(request.POST or None, initial={"on": row.skip_limit_on, "number": row.skip_limit})
    if request.method == "POST" and form.is_valid():
        workflow.set_skip_limit(request.user, form.cleaned_data["on"], form.cleaned_data["number"])
        limit = workflow.skip_limit()
        if limit is None:
            messages.success(request, "The skip limit is off. A reviewer can skip any number of documents.")
        else:
            messages.success(request, f"The skip limit is on. A reviewer can hold at most {limit} skipped "
                                      f"document{'' if limit == 1 else 's'} at one time.")
        return redirect("manage_settings")
    over = []
    limit = workflow.skip_limit()
    if limit is not None:
        over = list(User.objects.filter(is_staff=False)
                    .annotate(n=Count("documents", filter=Q(documents__status=S.IN_PROGRESS, documents__skipped_at__isnull=False)))
                    .filter(n__gt=limit).order_by("username"))
    return render(request, "review/manage_settings.html", {"nav": "settings", "form": form, "limit": limit, "over": over})


@admin_required
@require_http_methods(["GET", "POST"])
def reviewers(request):
    creating = request.method == "POST" and request.POST.get("action") == "create"
    form = NewAccountForm(request.POST if creating else None)
    if creating and form.is_valid():
        user = User.objects.create_user(username=form.cleaned_data["username"], password=form.cleaned_data["password"])
        Event.objects.create(user=request.user, action="account-created", detail=user.username)
        messages.success(request, f"Reviewer account '{user.username}' created. Give them the user name and the password.")
        return redirect("manage_reviewers")
    people = (User.objects.filter(is_staff=False).order_by("username")
              .annotate(n_submitted=Count("documents", filter=Q(documents__status=S.SUBMITTED)),
                        n_open=Count("documents", filter=Q(documents__status=S.IN_PROGRESS))))
    return render(request, "review/manage_reviewers.html", {"nav": "reviewers", "form": form, "people": people})


@admin_required
@require_POST
def reviewer_password(request, pk):
    user = get_object_or_404(User, pk=pk, is_staff=False)
    form = ResetPasswordForm(request.POST, user=user)
    if form.is_valid():
        user.set_password(form.cleaned_data["password"])
        user.save(update_fields=["password"])
        clear_login_lock(user.username)                 # a reviewer locked out by wrong passwords can sign in at once
        Event.objects.create(user=request.user, action="password-reset", detail=user.username)
        log.info("password-reset by=%s for=%s", request.user.get_username(), user.username)
        messages.success(request, f"New password set for '{user.username}'. They can sign in with it now.")
    else:
        messages.error(request, f"Password for '{user.username}' not changed: " + " ".join(form.errors.get("password", [])))
    return redirect("manage_reviewers")


@admin_required
@require_POST
def reviewer_active(request, pk):
    """Switches an account on or off. Their documents and output stay exactly as they are."""
    user = get_object_or_404(User, pk=pk, is_staff=False)
    user.is_active = request.POST.get("active") == "1"
    user.save(update_fields=["is_active"])
    Event.objects.create(user=request.user, action="account-on" if user.is_active else "account-off", detail=user.username)
    messages.success(request, f"Account '{user.username}' switched {'on' if user.is_active else 'off'}.")
    return redirect("manage_reviewers")
