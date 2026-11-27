from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views_auth, views_manage, views_review

urlpatterns = [
    path("", views_auth.home, name="home"),
    path("setup/", views_auth.setup, name="setup"),
    path("setup/site/", views_auth.site_name, name="site_name"),
    path("login/", views_auth.Login.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("password/", views_auth.ChangePassword.as_view(), name="password_change"),

    # reviewer
    path("review/", views_review.workspace, name="workspace"),
    path("review/image/<int:pk>/", views_review.image, name="image"),
    path("review/next/", views_review.next_document, name="next"),
    path("review/save/", views_review.save, name="save"),
    path("review/state/<int:pk>/", views_review.state, name="state"),
    path("review/submit/", views_review.submit, name="submit"),
    path("review/skip/", views_review.skip, name="skip"),
    path("review/resume/<int:pk>/", views_review.resume, name="resume"),
    path("review/dashboard/", views_review.dashboard, name="dashboard"),

    # administrator
    path("manage/load/", views_manage.load_data, name="manage_load"),
    path("manage/progress/", views_manage.progress, name="manage_progress"),
    path("manage/documents/<int:pk>/reset/", views_manage.document_reset, name="document_reset"),
    path("manage/reviewers/", views_manage.reviewers, name="manage_reviewers"),
    path("manage/settings/", views_manage.app_settings, name="manage_settings"),
    path("manage/reviewers/<int:pk>/password/", views_manage.reviewer_password, name="reviewer_password"),
    path("manage/reviewers/<int:pk>/active/", views_manage.reviewer_active, name="reviewer_active"),
]
