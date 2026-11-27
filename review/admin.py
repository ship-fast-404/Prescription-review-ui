"""Django's admin site: a read-mostly window on the tables, for anything the screens do not cover."""
from django.contrib import admin

from .models import Document, DocumentReset, Draft, Event, Installation, Review


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("doc_id", "status", "owner", "skipped_at", "assigned_at", "submitted_at")
    list_filter = ("status", "owner")
    search_fields = ("doc_id",)
    exclude = ("model_bytes",)
    readonly_fields = [f.name for f in Document._meta.fields if f.name != "model_bytes"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):          # ownership is never changed by hand
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Review)
class ReviewAdmin(ReadOnly):
    list_display = ("document", "reviewer", "changed", "submitted_at")
    list_filter = ("reviewer", "changed")


@admin.register(Draft)
class DraftAdmin(ReadOnly):
    list_display = ("document", "revision", "saved_at")


@admin.register(Event)
class EventAdmin(ReadOnly):
    list_display = ("at", "user", "action", "doc_id", "detail")
    list_filter = ("action", "user")


@admin.register(Installation)
class InstallationAdmin(ReadOnly):
    list_display = ("site_name", "set_at")


@admin.register(DocumentReset)
class DocumentResetAdmin(ReadOnly):
    list_display = ("document", "reviewer", "by", "at", "saves")
