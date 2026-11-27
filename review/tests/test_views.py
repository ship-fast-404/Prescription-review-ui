"""The screens over HTTP: who may open what, autosave, submit, skip, the administrator's pages."""
import json

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from review.models import Document, DocumentReset, Draft, Event, Installation, Review
from review.services import site, workflow

from .base import PASSWORD, DataFolderMixin, make_doc

User = get_user_model()


def post_json(client, url, payload):
    return client.post(url, data=json.dumps(payload), content_type="application/json")


class FirstStartTests(DataFolderMixin, TestCase):
    """A new installation: no account and no site name."""
    SITE = ""
    FORM = {"site_name": "Clinic-North", "username": "admin", "password": PASSWORD, "password_again": PASSWORD}

    def test_first_start_names_the_site_and_creates_the_administrator_once(self):
        self.assertRedirects(self.client.get("/"), reverse("setup"))
        self.assertRedirects(self.client.get(reverse("login")), reverse("setup"))
        self.assertContains(self.client.get(reverse("setup")), "Site name")
        r = self.client.post(reverse("setup"), self.FORM)
        self.assertRedirects(r, reverse("manage_load"))
        admin = User.objects.get()
        self.assertTrue(admin.is_staff and admin.is_superuser)
        self.assertEqual(Installation.objects.get().site_name, "Clinic-North")
        self.assertContains(self.client.get(reverse("manage_progress")), "Clinic-North")
        other = Client()
        self.assertRedirects(other.get(reverse("setup")), reverse("login"))
        other.post(reverse("setup"), dict(self.FORM, username="intruder", site_name="Other"))
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(Installation.objects.get().site_name, "Clinic-North")

    def test_setup_refuses_weak_or_mismatched_passwords(self):
        r = self.client.post(reverse("setup"), dict(self.FORM, password="1234567", password_again="1234567"))
        self.assertContains(r, "at least 8 characters")
        r = self.client.post(reverse("setup"), dict(self.FORM, password_again=PASSWORD + "x"))
        self.assertContains(r, "not the same")
        self.assertEqual(User.objects.count(), 0)
        self.assertFalse(Installation.objects.exists())

    def test_setup_refuses_a_site_name_that_cannot_be_a_folder(self):
        for bad in ("", "x", "North Clinic", "../up", ".hidden", "a/b", "-dash", "n" * 41):
            r = self.client.post(reverse("setup"), dict(self.FORM, site_name=bad))
            self.assertEqual(r.status_code, 200, bad)
            self.assertEqual(User.objects.count(), 0, bad)                 # no account without a site name
            self.assertFalse(Installation.objects.exists(), bad)

    def test_the_output_of_a_new_installation_is_under_its_site_name(self):
        self.client.post(reverse("setup"), self.FORM)
        r1 = self.reviewer("Reviewer1")
        self.load_docs(1)
        doc = workflow.current_document(r1)
        workflow.submit(r1, doc.pk, "final", 0)
        folder = self.output_root / "Clinic-North" / "Reviewer1" / "rx_001"
        self.assertEqual((folder / "annotated_submitted_verbatim.txt").read_text(), "final")
        info = json.loads((folder / "review_info.json").read_text())
        self.assertEqual((info["site"], info["reviewer"], info["document_id"]), ("Clinic-North", "Reviewer1", "rx_001"))
        self.assertEqual([p.name for p in self.output_root.iterdir()], ["Clinic-North"])


class InstallationWithoutSiteNameTests(DataFolderMixin, TestCase):
    """An installation that was set up before the site name existed: accounts, and folders in output/<reviewer>/."""
    SITE = ""

    def setUp(self):
        super().setUp()
        self.admin()
        self.r1 = self.reviewer("reviewer1")
        self.load_docs(2)

    def earlier_folders(self):
        """One submitted and one in-progress document, laid out as before the site name."""
        Installation.objects.create(pk=1, site_name="tmp")
        done = workflow.current_document(self.r1)
        workflow.submit(self.r1, done.pk, "finished", 0)
        open_doc = workflow.current_document(self.r1)
        workflow.save_draft(self.r1, open_doc.pk, "half done", 0)
        (self.output_root / "tmp" / "reviewer1").rename(self.output_root / "reviewer1")
        (self.output_root / "tmp").rmdir()
        Installation.objects.all().delete()
        Review.objects.update(output_dir=str(self.output_root / "reviewer1" / "rx_001"))
        return done, open_doc

    def test_nothing_works_until_the_administrator_names_the_site(self):
        self.client.login(username="reviewer1", password=PASSWORD)
        for name in ("workspace", "dashboard"):
            r = self.client.get(reverse(name))
            self.assertContains(r, "Ask the administrator to sign in")
        r = post_json(self.client, reverse("save"), {"doc": 1, "text": "x", "revision": 0})
        self.assertEqual((r.status_code, r.json()["error"]), (409, "no_site"))
        self.assertFalse(Document.objects.exclude(status="UNASSIGNED").exists())      # no document was handed out
        self.assertRedirects(self.client.get(reverse("site_name")), reverse("home"), fetch_redirect_response=False)
        admin = Client()
        admin.login(username="admin", password=PASSWORD)
        for name in ("manage_progress", "manage_load", "manage_reviewers"):
            self.assertRedirects(admin.get(reverse(name)), reverse("site_name"))
        self.assertEqual(list(self.output_root.iterdir()), [])

    def test_naming_the_site_moves_the_earlier_folders_and_changes_no_content(self):
        done, open_doc = self.earlier_folders()
        before = {p.relative_to(self.output_root / "reviewer1"): p.read_bytes()
                  for p in (self.output_root / "reviewer1").rglob("*") if p.is_file()}
        admin = Client()
        admin.login(username="admin", password=PASSWORD)
        r = admin.post(reverse("site_name"), {"site_name": "reviewer1"})               # would be moved into itself
        self.assertContains(r, "already the name of a reviewer")
        r = admin.post(reverse("site_name"), {"site_name": "Clinic-North"}, follow=True)
        self.assertContains(r, "2 existing document folder(s) moved")
        moved = self.output_root / "Clinic-North" / "reviewer1"
        after = {p.relative_to(moved): p.read_bytes() for p in moved.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        self.assertEqual([p.name for p in self.output_root.iterdir()], ["Clinic-North"])
        self.assertEqual(Review.objects.get().output_dir, str(moved / "rx_001"))
        self.assertEqual(Event.objects.filter(action="site-name", detail="Clinic-North").count(), 1)
        # the reviewer goes on where they were, and the finished folder is still never written into
        self.client.login(username="reviewer1", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("workspace")).status_code, 200)
        workflow.submit(self.r1, open_doc.pk, "all done", 1)
        self.assertEqual((moved / "rx_002" / "annotated_submitted_verbatim.txt").read_text(), "all done")
        self.assertEqual(json.loads((moved / "rx_002" / "review_info.json").read_text())["site"], "Clinic-North")
        self.assertEqual((moved / "rx_001" / "annotated_submitted_verbatim.txt").read_text(), "finished")

    def test_the_site_name_is_given_once(self):
        admin = Client()
        admin.login(username="admin", password=PASSWORD)
        admin.post(reverse("site_name"), {"site_name": "Clinic-North"})
        self.assertRedirects(admin.get(reverse("site_name")), reverse("home"), fetch_redirect_response=False)
        admin.post(reverse("site_name"), {"site_name": "Clinic-South"})
        self.assertEqual(Installation.objects.get().site_name, "Clinic-North")
        with self.assertRaises(site.SiteError):
            site.set_name("Clinic-South")

    def test_sync_output_waits_for_the_name_and_then_finishes_the_move(self):
        import io
        from django.core.management import call_command
        self.earlier_folders()
        out, err = io.StringIO(), io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)
        self.assertIn("no site name yet", out.getvalue())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual([p.name for p in self.output_root.iterdir()], ["reviewer1"])   # nothing moved, nothing written
        Installation.objects.create(pk=1, site_name="Clinic-North")                     # named, but the move did not happen
        (self.output_root / "Clinic-South" / "reviewer9" / "rx_500").mkdir(parents=True)  # another site's output is left alone
        (self.output_root / "Clinic-South" / "reviewer9" / "rx_500" / "model_verbatim.txt").write_text("m")
        out = io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)
        self.assertIn("2 document folder(s) moved into output/Clinic-North/", out.getvalue())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(sorted(p.name for p in self.output_root.iterdir()), ["Clinic-North", "Clinic-South"])
        self.assertEqual(Review.objects.get().output_dir, str(self.output_root / "Clinic-North" / "reviewer1" / "rx_001"))
        out = io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)                             # a second run has nothing to do
        self.assertEqual(out.getvalue() + err.getvalue(), "")


class SetupAndLoginTests(DataFolderMixin, TestCase):
    def test_each_role_lands_on_its_own_screen(self):
        self.admin()
        self.reviewer("reviewer1")
        self.client.login(username="admin", password=PASSWORD)
        self.assertRedirects(self.client.get("/"), reverse("manage_progress"))
        self.assertRedirects(self.client.get(reverse("workspace")), reverse("manage_progress"))
        self.client.logout()
        self.client.login(username="reviewer1", password=PASSWORD)
        self.assertRedirects(self.client.get("/"), reverse("dashboard"))
        for name in ("manage_load", "manage_progress", "manage_reviewers"):
            self.assertRedirects(self.client.get(reverse(name)), reverse("dashboard"))
        self.assertEqual(self.client.post(reverse("manage_load"), {"action": "load", "folder": str(self.input_dir)}).status_code, 302)

    def test_anonymous_visitors_are_sent_to_login(self):
        self.admin()
        for name in ("workspace", "dashboard", "manage_load", "manage_progress", "manage_reviewers", "password_change"):
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 302, name)
            self.assertIn(reverse("login"), r["Location"])

    def test_repeated_wrong_passwords_lock_the_user_name(self):
        self.admin()
        self.reviewer("reviewer1")
        for _ in range(5):
            self.client.post(reverse("login"), {"username": "reviewer1", "password": "wrong"})
        r = self.client.post(reverse("login"), {"username": "reviewer1", "password": PASSWORD})
        self.assertContains(r, "Too many wrong passwords")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_wrong_password_says_how_many_tries_are_left(self):
        self.reviewer("reviewer1")
        r = self.client.post(reverse("login"), {"username": "reviewer1", "password": "wrong"})
        self.assertContains(r, "4 more tries")
        for _ in range(3):
            r = self.client.post(reverse("login"), {"username": "reviewer1", "password": "wrong"})
        self.assertContains(r, "1 more try before")
        r = self.client.post(reverse("login"), {"username": "reviewer1", "password": "wrong"})
        self.assertContains(r, "Too many wrong passwords")

    def test_the_case_of_the_user_name_does_not_matter_at_login(self):
        self.reviewer("Reviewer1")
        for typed in ("reviewer1", "REVIEWER1", " Reviewer1 "):
            client = Client()
            r = client.post(reverse("login"), {"username": typed, "password": PASSWORD})
            self.assertEqual(r.status_code, 302, typed)
            self.assertEqual(client.session["_auth_user_id"], str(User.objects.get(username="Reviewer1").pk))
        r = Client().post(reverse("login"), {"username": "reviewer1", "password": PASSWORD.upper()})
        self.assertContains(r, "Wrong user name or password")          # the password stays exact

    def test_a_reviewer_changes_their_own_password(self):
        self.reviewer("Reviewer1")
        self.reviewer("Reviewer2")                                     # created with the same password
        self.client.login(username="Reviewer1", password=PASSWORD)
        r = self.client.get(reverse("password_change"))
        self.assertContains(r, "For the account <b>Reviewer1</b>")
        new = "Sunrise-Field-42"
        r = self.client.post(reverse("password_change"), {"old_password": PASSWORD, "new_password1": new, "new_password2": new}, follow=True)
        self.assertContains(r, "The password of &#x27;Reviewer1&#x27; was changed")
        self.assertEqual(self.client.session["_auth_user_id"], str(User.objects.get(username="Reviewer1").pk))   # still signed in
        self.assertFalse(Client().login(username="Reviewer1", password=PASSWORD))
        self.assertTrue(Client().login(username="Reviewer1", password=new))
        self.assertTrue(Client().login(username="Reviewer2", password=PASSWORD))      # the other account is untouched
        from review.models import Event
        self.assertEqual(Event.objects.filter(action="password-change", detail="Reviewer1").count(), 1)

    def test_a_refused_password_change_says_so_and_changes_nothing(self):
        self.reviewer("Reviewer1")
        self.client.login(username="Reviewer1", password=PASSWORD)
        url = reverse("password_change")
        good = "Sunrise-Field-42"
        cases = [({"old_password": PASSWORD, "new_password1": good, "new_password2": good + "x"}, "the two new passwords are not the same"),
                 ({"old_password": "not-the-password", "new_password1": good, "new_password2": good}, "the current password you typed is not right"),
                 ({"old_password": PASSWORD, "new_password1": "Ab-1", "new_password2": "Ab-1"}, "fewer than 8 characters")]
        for data, reason in cases:
            with self.assertLogs("review", level="INFO") as logged:
                r = self.client.post(url, data)
            self.assertContains(r, "Your password was NOT changed, because")
            self.assertContains(r, reason)
            self.assertIn("password-change-refused user=Reviewer1 reason=password_", logged.output[0])
            for value in data.values():
                self.assertNotIn(value, logged.output[0])              # the log never holds a password
        self.assertTrue(Client().login(username="Reviewer1", password=PASSWORD))
        for data, _ in cases:
            self.assertFalse(Client().login(username="Reviewer1", password=data["new_password1"]))

    def test_any_password_of_eight_characters_is_accepted(self):
        self.reviewer("Reviewer1")
        self.client.login(username="Reviewer1", password=PASSWORD)
        current = PASSWORD
        for new in ("Reviewer1@123", "password123", "12345678", "Reviewer1"):       # 8 or more characters is the only rule
            r = self.client.post(reverse("password_change"), {"old_password": current, "new_password1": new, "new_password2": new}, follow=True)
            self.assertContains(r, "was changed", msg_prefix=new)
            self.assertTrue(Client().login(username="Reviewer1", password=new), new)
            current = new

    def test_a_new_password_from_the_administrator_ends_the_lock(self):
        self.admin()
        user = self.reviewer("Reviewer1")
        for _ in range(5):
            self.client.post(reverse("login"), {"username": "reviewer1", "password": "wrong"})
        self.assertContains(self.client.post(reverse("login"), {"username": "Reviewer1", "password": PASSWORD}), "Too many wrong passwords")
        admin = Client()
        admin.login(username="admin", password=PASSWORD)
        admin.post(reverse("reviewer_password", args=[user.pk]), {"password": "a-brand-new-secret"})
        r = self.client.post(reverse("login"), {"username": "Reviewer1", "password": "a-brand-new-secret"})
        self.assertEqual(r.status_code, 302)

    def test_every_screen_has_a_log_out_button(self):
        self.admin()
        self.reviewer("reviewer1")
        self.client.login(username="admin", password=PASSWORD)
        for name in ("manage_load", "manage_progress", "manage_reviewers"):
            r = self.client.get(reverse(name))
            self.assertContains(r, f'action="{reverse("logout")}"')
            self.assertContains(r, ">Log out</button>")
        self.client.logout()
        self.client.login(username="reviewer1", password=PASSWORD)
        self.load_docs(1)
        self.client.post(reverse("next"))
        for name in ("workspace", "dashboard"):
            self.assertContains(self.client.get(reverse(name)), ">Log out</button>")

    def test_logout_needs_a_post(self):
        self.admin()
        self.client.login(username="admin", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("login"))


class ReviewerScreenTests(DataFolderMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(3)
        self.c1, self.c2 = Client(), Client()
        self.c1.login(username="reviewer1", password=PASSWORD)
        self.c2.login(username="reviewer2", password=PASSWORD)

    def test_workspace_hands_out_documents_and_survives_logout(self):
        self.assertRedirects(self.c1.get(reverse("workspace")), reverse("dashboard"))      # looking hands out nothing
        self.assertEqual(Document.objects.filter(owner__isnull=False).count(), 0)
        r = self.c1.post(reverse("next"), follow=True)
        self.assertContains(r, "rx_001")
        self.assertContains(r, "Tab. Amlang 5mg")
        doc = Document.objects.get(doc_id="rx_001")
        self.assertEqual(post_json(self.c1, reverse("save"), {"doc": doc.pk, "text": "Tab. Amlong 5mg", "revision": 0}).json()["revision"], 1)
        self.c1.post(reverse("logout"))
        self.assertContains(self.c2.post(reverse("next"), follow=True), "rx_002")
        self.assertNotContains(self.c2.get(reverse("workspace")), "rx_001")
        self.c1.login(username="reviewer1", password=PASSWORD)
        r = self.c1.get(reverse("workspace"))
        self.assertContains(r, "rx_001")
        self.assertContains(r, "Tab. Amlong 5mg")
        self.assertEqual(r["Cache-Control"], "no-store")

    def test_the_image_is_only_for_the_owner(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        r = self.c1.get(reverse("image", args=[doc.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), (self.input_dir / "rx_001" / "page.png").read_bytes())
        self.assertEqual(r["Content-Type"], "image/png")
        self.assertEqual(self.c2.get(reverse("image", args=[doc.pk])).status_code, 404)
        self.assertEqual(Client().get(reverse("image", args=[doc.pk])).status_code, 302)
        unassigned = Document.objects.get(doc_id="rx_003")
        self.assertEqual(self.c1.get(reverse("image", args=[unassigned.pk])).status_code, 404)

    def test_autosave_answers(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        url = reverse("save")
        self.assertEqual(post_json(self.c1, url, {"doc": doc.pk, "text": "a", "revision": 0}).status_code, 200)
        stale = post_json(self.c1, url, {"doc": doc.pk, "text": "old tab", "revision": 0})
        self.assertEqual((stale.status_code, stale.json()["error"], stale.json()["revision"]), (409, "conflict", 1))
        self.assertEqual(post_json(self.c2, url, {"doc": doc.pk, "text": "hijack", "revision": 1}).status_code, 403)
        self.assertEqual(post_json(Client(), url, {"doc": doc.pk, "text": "x", "revision": 1}).status_code, 401)
        self.assertEqual(self.c1.post(url, data="not json", content_type="application/json").status_code, 400)
        self.assertEqual(post_json(self.c1, url, {"doc": doc.pk, "text": 5, "revision": 1}).status_code, 400)
        self.assertEqual(self.c1.get(url).status_code, 405)
        self.assertEqual(Draft.objects.get(document=doc).text, "a")
        # the last save of a closing page arrives as an ordinary form
        closing = self.c1.post(url, {"doc": doc.pk, "text": "typed while closing\r\n", "revision": 1})
        self.assertEqual((closing.status_code, closing.json()["revision"]), (200, 2))
        self.assertEqual(Draft.objects.get(document=doc).text, "typed while closing\n")
        self.assertEqual(self.c1.post(url, {"doc": doc.pk}).status_code, 400)

    def test_state_tells_the_page_what_the_server_holds(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        post_json(self.c1, reverse("save"), {"doc": doc.pk, "text": "newer", "revision": 0})
        r = self.c1.get(reverse("state", args=[doc.pk]))
        self.assertEqual((r.json()["status"], r.json()["revision"], r.json()["text"]), ("IN_PROGRESS", 1, "newer"))
        self.assertEqual(self.c2.get(reverse("state", args=[doc.pk])).status_code, 403)
        self.assertEqual(Client().get(reverse("state", args=[doc.pk])).status_code, 401)
        workflow.submit(self.r1, doc.pk, "newer", 1)
        self.assertEqual(self.c1.get(reverse("state", args=[doc.pk])).json()["status"], "SUBMITTED")

    def test_posts_without_the_csrf_token_are_refused(self):
        strict = Client(enforce_csrf_checks=True)
        strict.login(username="reviewer1", password=PASSWORD)
        workflow.current_document(self.r1)
        doc = Document.objects.get(doc_id="rx_001")
        self.assertEqual(post_json(strict, reverse("save"), {"doc": doc.pk, "text": "x", "revision": 0}).status_code, 403)
        self.assertEqual(strict.post(reverse("submit"), {"doc": doc.pk, "text": "x", "revision": 0}).status_code, 403)
        self.assertEqual(Document.objects.get(pk=doc.pk).status, "IN_PROGRESS")

    def test_submit_writes_the_folder_and_opens_the_next_document(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        r = self.c1.post(reverse("submit"), {"doc": doc.pk, "text": "Tab. Amlong 5mg\r\n1-0-1\r\n", "revision": 0, "then": "next"}, follow=True)
        self.assertContains(r, "rx_001 submitted.")
        self.assertContains(r, "rx_002")
        folder = self.output_dir / "reviewer1" / "rx_001"
        self.assertEqual((folder / "annotated_submitted_verbatim.txt").read_bytes(), b"Tab. Amlong 5mg\n1-0-1\n")
        self.assertEqual((folder / "model_verbatim.txt").read_bytes(), (self.input_dir / "rx_001" / "model.txt").read_bytes())
        self.assertContains(self.c1.get(reverse("dashboard")), "rx_001")
        again = self.c1.post(reverse("submit"), {"doc": doc.pk, "text": "changed my mind", "revision": 1}, follow=True)
        self.assertContains(again, "already been submitted")
        self.assertEqual((folder / "annotated_submitted_verbatim.txt").read_bytes(), b"Tab. Amlong 5mg\n1-0-1\n")

    def test_autosave_and_skip_reach_the_folder_on_disk(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        folder = self.output_dir / "reviewer1" / "rx_001"
        r = post_json(self.c1, reverse("save"), {"doc": doc.pk, "text": "typed", "revision": 0})
        self.assertEqual((r.json()["revision"], r.json()["on_disk"]), (1, True))
        self.assertEqual((folder / "annotated_intermediate_verbatim.txt").read_text(), "typed")
        self.c1.post(reverse("skip"), {"doc": doc.pk, "text": "typed more", "revision": 1, "then": "stop"})
        self.assertEqual((folder / "annotated_intermediate_verbatim.txt").read_text(), "typed more")
        self.assertEqual((folder / "annotated_intermediate_verbatim.txt.bak").read_text(), "typed")
        self.assertFalse((folder / "annotated_submitted_verbatim.txt").exists())

    def test_a_save_the_disk_refuses_is_reported_but_not_lost(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        folder = self.output_dir / "reviewer1" / "rx_001"
        folder.mkdir(parents=True)
        (folder / "annotated_submitted_verbatim.txt").write_text("someone else's work")
        r = post_json(self.c1, reverse("save"), {"doc": doc.pk, "text": "typed", "revision": 0})
        self.assertEqual((r.status_code, r.json()["on_disk"]), (200, False))
        self.assertEqual(Draft.objects.get(document=doc).text, "typed")
        r = self.c1.post(reverse("skip"), {"doc": doc.pk, "text": "typed more", "revision": 1, "then": "stop"}, follow=True)
        self.assertContains(r, "could not be written to your output folder")
        self.assertEqual((folder / "annotated_submitted_verbatim.txt").read_text(), "someone else's work")

    def test_another_reviewer_cannot_submit_or_skip_it(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        for name in ("submit", "skip"):
            r = self.c2.post(reverse(name), {"doc": doc.pk, "text": "hijack", "revision": 0}, follow=True)
            self.assertContains(r, "not assigned to you")
        self.assertEqual(self.c2.post(reverse("resume", args=[doc.pk])).status_code, 302)
        doc.refresh_from_db()
        self.assertEqual((doc.status, doc.owner, doc.draft.text), ("IN_PROGRESS", self.r1, doc.model_text))
        self.assertFalse((self.output_dir / "reviewer2" / "rx_001").exists())

    def test_skip_and_resume(self):
        self.c1.post(reverse("next"))
        first = Document.objects.get(doc_id="rx_001")
        r = self.c1.post(reverse("skip"), {"doc": first.pk, "text": "half", "revision": 0, "then": "next"}, follow=True)
        self.assertContains(r, "put aside")
        self.assertEqual(workflow.current_document(self.r1).doc_id, "rx_002")
        self.assertContains(r, reverse("resume", args=[first.pk]))
        r = self.c1.post(reverse("resume", args=[first.pk]), follow=True)
        self.assertEqual(workflow.current_document(self.r1).doc_id, "rx_001")
        self.assertContains(r, "half")

    def test_dashboard_shows_only_the_reviewers_own_work(self):
        r = self.c1.get(reverse("dashboard"))
        self.assertContains(r, "Get the next document")
        self.assertEqual(Document.objects.filter(owner__isnull=False).count(), 0)       # looking hands out nothing
        self.assertEqual((r.context["counts"], r.context["current"]), ({"submitted": 0, "skipped": 0, "unassigned": 3}, None))

        first = workflow.current_document(self.r1)                                       # rx_001
        workflow.submit(self.r1, first.pk, "Tab. Amlong 5mg", 0)
        second = workflow.current_document(self.r1)                                      # rx_002
        workflow.skip(self.r1, second.pk, "half done", 0)
        third = workflow.current_document(self.r1)                                       # rx_003

        r = self.c1.get(reverse("dashboard"))
        self.assertEqual(r.context["counts"], {"submitted": 1, "skipped": 1, "unassigned": 0})
        self.assertEqual((r.context["submitted_today"], r.context["edited"]), (1, 1))
        self.assertEqual(r.context["current"].pk, third.pk)
        self.assertFalse(r.context["current"].edited)
        self.assertEqual([(d.doc_id, d.edited) for d in r.context["skipped"]], [("rx_002", True)])
        self.assertEqual([x.document.doc_id for x in r.context["reviews"]], ["rx_001"])
        self.assertContains(r, "Continue")
        self.assertContains(r, reverse("resume", args=[second.pk]))
        self.assertEqual(r["Cache-Control"], "no-store")

        other = self.c2.get(reverse("dashboard"))                                        # reviewer2 sees none of it
        self.assertEqual(other.context["counts"], {"submitted": 0, "skipped": 0, "unassigned": 0})
        for name in ("rx_001", "rx_002", "rx_003"):
            self.assertNotContains(other, name)
        self.assertContains(other, "No documents are left for you")

    def test_reopening_from_the_dashboard(self):
        first = workflow.current_document(self.r1)
        workflow.skip(self.r1, first.pk)
        second = workflow.current_document(self.r1)
        r = self.c1.post(reverse("resume", args=[first.pk]), follow=True)
        self.assertContains(r, "rx_001")
        self.assertEqual(workflow.peek_current(self.r1).pk, first.pk)
        dash = self.c1.get(reverse("dashboard"))
        self.assertEqual([d.pk for d in dash.context["skipped"]], [second.pk])

    def test_skip_alone_hands_out_nothing(self):
        self.c1.post(reverse("next"))
        first = Document.objects.get(doc_id="rx_001")
        r = self.c1.post(reverse("skip"), {"doc": first.pk, "text": "half", "revision": 0, "then": "stop"}, follow=True)
        self.assertRedirects(r, reverse("dashboard"))
        self.assertContains(r, "No new document was given to you")
        self.assertIsNone(workflow.peek_current(self.r1))
        self.assertEqual(Document.objects.filter(owner=self.r1).count(), 1)                # only the skipped one
        self.assertEqual(Document.objects.filter(status="UNASSIGNED").count(), 2)          # the rest stay free
        self.assertContains(self.c2.post(reverse("next"), follow=True), "rx_002")          # and go to others
        self.assertRedirects(self.c1.get(reverse("workspace")), reverse("dashboard"))      # looking still hands out nothing

    def test_submit_alone_hands_out_nothing(self):
        self.c1.post(reverse("next"))
        first = Document.objects.get(doc_id="rx_001")
        r = self.c1.post(reverse("submit"), {"doc": first.pk, "text": "done", "revision": 0, "then": "stop"})
        self.assertRedirects(r, reverse("dashboard"))
        self.assertEqual(Document.objects.get(pk=first.pk).status, "SUBMITTED")
        self.assertIsNone(workflow.peek_current(self.r1))
        self.assertEqual(Document.objects.filter(status="UNASSIGNED").count(), 2)

    def test_next_is_a_post_and_gives_one_document(self):
        self.assertEqual(self.c1.get(reverse("next")).status_code, 405)
        for _ in range(3):
            self.c1.post(reverse("next"))
        self.assertEqual(Document.objects.filter(owner=self.r1).count(), 1)
        self.assertEqual(Client().post(reverse("next")).status_code, 302)

    def test_incomplete_forms_change_nothing(self):
        self.c1.post(reverse("next"))
        r = self.c1.post(reverse("submit"), {"doc": "abc"}, follow=True)
        self.assertContains(r, "incomplete")
        self.assertEqual(Document.objects.filter(status="SUBMITTED").count(), 0)

    def test_nothing_left_page(self):
        for doc in Document.objects.all():
            user = self.r1
            d = workflow.current_document(user)
            workflow.submit(user, d.pk, d.draft.text, 0)
        self.assertContains(self.c1.post(reverse("next"), follow=True), "No documents are left for you")
        self.assertRedirects(self.c1.get(reverse("workspace")), reverse("dashboard"))

    def test_a_missing_image_is_reported_not_crashed(self):
        self.c1.post(reverse("next"))
        doc = Document.objects.get(doc_id="rx_001")
        (self.input_dir / "rx_001" / "page.png").unlink()
        self.assertContains(self.c1.get(reverse("workspace")), "no longer where it was loaded from")
        self.assertEqual(self.c1.get(reverse("image", args=[doc.pk])).status_code, 404)

    def test_a_switched_off_reviewer_is_logged_out_and_keeps_their_document(self):
        self.c1.post(reverse("next"))
        User.objects.filter(pk=self.r1.pk).update(is_active=False)
        self.assertEqual(self.c1.get(reverse("workspace")).status_code, 302)
        self.assertFalse(Client().login(username="reviewer1", password=PASSWORD))
        self.assertEqual(Document.objects.get(doc_id="rx_001").owner, self.r1)


class AdministratorScreenTests(DataFolderMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin()
        self.client.login(username="admin", password=PASSWORD)

    def test_scan_then_load_then_load_again(self):
        for i in range(1, 4):
            make_doc(self.input_dir, f"rx_{i:03d}", seed=i)
        (self.input_dir / "broken").mkdir()
        r = self.client.get(reverse("manage_load"))
        self.assertContains(r, str(self.input_dir))
        r = self.client.post(reverse("manage_load"), {"action": "scan", "folder": str(self.input_dir)})
        self.assertContains(r, "Load 3 documents")
        self.assertContains(r, "no image")
        self.assertEqual(Document.objects.count(), 0)
        r = self.client.post(reverse("manage_load"), {"action": "load", "folder": str(self.input_dir)})
        self.assertContains(r, "3 documents loaded")
        self.assertEqual(Document.objects.count(), 3)
        r = self.client.post(reverse("manage_load"), {"action": "load", "folder": str(self.input_dir)})
        self.assertContains(r, "0 documents added")
        self.assertEqual(Document.objects.count(), 3)
        r = self.client.post(reverse("manage_load"), {"action": "scan", "folder": "/nowhere/at/all"})
        self.assertContains(r, "does not exist")

    def test_reviewer_accounts(self):
        url = reverse("manage_reviewers")
        r = self.client.post(url, {"action": "create", "username": "reviewer1", "password": PASSWORD, "password_again": PASSWORD}, follow=True)
        self.assertContains(r, "created")
        user = User.objects.get(username="reviewer1")
        self.assertFalse(user.is_staff)
        self.assertContains(self.client.post(url, {"action": "create", "username": "Reviewer1", "password": PASSWORD, "password_again": PASSWORD}), "already taken")
        self.assertContains(self.client.post(url, {"action": "create", "username": "../x", "password": PASSWORD, "password_again": PASSWORD}), "2 to 30 letters")
        self.assertEqual(User.objects.filter(is_staff=False).count(), 1)

        self.client.post(reverse("reviewer_password", args=[user.pk]), {"password": "a-brand-new-secret"})
        self.assertTrue(Client().login(username="reviewer1", password="a-brand-new-secret"))
        r = self.client.post(reverse("reviewer_password", args=[user.pk]), {"password": "123"}, follow=True)
        self.assertContains(r, "not changed")

        self.client.post(reverse("reviewer_active", args=[user.pk]), {"active": "0"})
        self.assertFalse(Client().login(username="reviewer1", password="a-brand-new-secret"))
        self.client.post(reverse("reviewer_active", args=[user.pk]), {"active": "1"})
        self.assertTrue(Client().login(username="reviewer1", password="a-brand-new-secret"))
        admin = User.objects.get(username="admin")
        self.assertEqual(self.client.post(reverse("reviewer_active", args=[admin.pk]), {"active": "0"}).status_code, 404)

    def test_progress_counts_match_the_output_folders(self):
        r1, r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(5)
        for user, n in ((r1, 2), (r2, 1)):
            for _ in range(n):
                d = workflow.current_document(user)
                workflow.submit(user, d.pk, "ok", 0)
        workflow.current_document(r1)
        r = self.client.get(reverse("manage_progress"))
        self.assertEqual(r.context["totals"], {"loaded": 5, "submitted": 3, "in_progress": 1, "unassigned": 1})
        rows = {x["user"].username: x for x in r.context["reviewers"]}
        self.assertEqual((rows["reviewer1"]["submitted"], rows["reviewer1"]["in_folder"], rows["reviewer1"]["current"].doc_id), (2, 2, "rx_004"))
        self.assertEqual((rows["reviewer2"]["submitted"], rows["reviewer2"]["in_folder"], rows["reviewer2"]["current"]), (1, 1, None))
        self.assertFalse(r.context["mismatch"])
        self.assertContains(r, "output/test-site</code>")
        self.assertContains(r, ">reviewer1/<")

    def test_no_screen_lets_the_administrator_assign_or_edit(self):
        r1 = self.reviewer("reviewer1")
        self.load_docs(2)
        doc = workflow.current_document(r1)
        self.assertEqual(self.client.post(reverse("submit"), {"doc": doc.pk, "text": "x", "revision": 0}).status_code, 302)
        self.assertEqual(post_json(self.client, reverse("save"), {"doc": doc.pk, "text": "x", "revision": 0}).status_code, 403)
        self.assertEqual(self.client.get(reverse("image", args=[doc.pk])).status_code, 302)
        doc.refresh_from_db()
        self.assertEqual((doc.status, doc.draft.text), ("IN_PROGRESS", doc.model_text))
        self.assertEqual(self.client.get(f"/admin/review/document/{doc.pk}/change/").status_code, 200)   # visible, read-only
        self.client.post(f"/admin/review/document/{doc.pk}/change/", {"owner": "", "status": "UNASSIGNED"})
        doc.refresh_from_db()
        self.assertEqual(doc.owner, r1)


class ResetScreenTests(DataFolderMixin, TestCase):
    """Reset on the Progress page: a skipped document goes back to the pool for another reviewer."""

    def setUp(self):
        super().setUp()
        self.admin()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(3)
        self.skipped = workflow.current_document(self.r1)                          # rx_001, skipped
        workflow.skip(self.r1, self.skipped.pk, "half done", 0)
        self.current = workflow.current_document(self.r1)                          # rx_002, being worked on
        self.client.login(username="admin", password=PASSWORD)

    def test_progress_offers_reset_for_skipped_documents_only(self):
        r = self.client.get(reverse("manage_progress"))
        self.assertContains(r, reverse("document_reset", args=[self.skipped.pk]))
        self.assertNotContains(r, reverse("document_reset", args=[self.current.pk]))
        self.assertContains(r, "only when skipped")
        self.assertNotContains(r, "waiting for another reviewer")

    def test_reset_puts_the_document_back_and_the_other_reviewer_gets_it(self):
        r = self.client.post(reverse("document_reset", args=[self.skipped.pk]), follow=True)
        self.assertRedirects(r, reverse("manage_progress"))
        self.assertContains(r, "rx_001 was taken back from &#x27;reviewer1&#x27;")
        self.assertContains(r, "Reset, waiting for another reviewer")
        self.assertContains(r, "goes to the next reviewer who asks")
        self.assertEqual(r.context["totals"]["unassigned"], 2)
        # reviewer1 no longer has it and is not offered it; the count on their screen leaves it out
        c1 = Client()
        c1.login(username="reviewer1", password=PASSWORD)
        d = c1.get(reverse("dashboard"))
        self.assertEqual((d.context["counts"]["skipped"], d.context["counts"]["unassigned"]), (0, 1))
        self.assertEqual(post_json(c1, reverse("save"), {"doc": self.skipped.pk, "text": "late", "revision": 1}).status_code, 403)   # not theirs any more
        # reviewer2 asks for the next document and gets it; Progress shows it in progress, with where it came from
        c2 = Client()
        c2.login(username="reviewer2", password=PASSWORD)
        self.assertContains(c2.post(reverse("next"), follow=True), "rx_001")
        self.assertContains(c2.get(reverse("workspace")), "Tab. Amlang 5mg")
        self.assertNotContains(c2.get(reverse("workspace")), "half done")
        r = self.client.get(reverse("manage_progress"))
        self.assertContains(r, "reset from reviewer1")
        self.assertNotContains(r, "waiting for another reviewer")
        row = [d for d in r.context["unfinished"] if d.doc_id == "rx_001"][0]
        self.assertEqual((row.owner.username, row.reset_from), ("reviewer2", "reviewer1"))

    def test_reset_is_refused_for_a_document_that_is_not_skipped(self):
        r = self.client.post(reverse("document_reset", args=[self.current.pk]), follow=True)
        self.assertContains(r, "Only a skipped document can be reset")
        self.assertEqual(DocumentReset.objects.count(), 0)
        self.assertEqual(Document.objects.get(pk=self.current.pk).owner, self.r1)
        self.assertEqual(self.client.get(reverse("document_reset", args=[self.skipped.pk])).status_code, 405)

    def test_a_reviewer_cannot_reset(self):
        c1 = Client()
        c1.login(username="reviewer1", password=PASSWORD)
        self.assertRedirects(c1.post(reverse("document_reset", args=[self.skipped.pk])), reverse("dashboard"))
        self.assertEqual(Document.objects.get(pk=self.skipped.pk).owner, self.r1)
        self.assertEqual(DocumentReset.objects.count(), 0)

    def test_progress_says_when_no_reviewer_is_left_to_take_a_reset_document(self):
        workflow.reset_document(User.objects.get(username="admin"), self.skipped.pk)
        taken = workflow.current_document(self.r2)
        workflow.skip(self.r2, taken.pk)
        workflow.reset_document(User.objects.get(username="admin"), taken.pk)
        r = self.client.get(reverse("manage_progress"))
        self.assertContains(r, "no reviewer can take it")
        self.assertContains(r, "reviewer1, reviewer2")
        self.reviewer("reviewer3")
        self.assertNotContains(self.client.get(reverse("manage_progress")), "no reviewer can take it")


class SkipLimitSettingTests(DataFolderMixin, TestCase):
    """The administrator switches the skip limit on and off, and sets the number."""

    def setUp(self):
        super().setUp()
        self.admin()
        self.r1 = self.reviewer("reviewer1")
        self.load_docs(6)
        self.client.login(username="admin", password=PASSWORD)
        self.c1 = Client()
        self.c1.login(username="reviewer1", password=PASSWORD)
        self.url = reverse("manage_settings")

    def skip_current(self):
        doc = workflow.current_document(self.r1)
        return self.c1.post(reverse("skip"), {"doc": doc.pk, "text": doc.draft.text, "revision": doc.draft.revision, "then": "next"}, follow=True)

    def test_the_limit_is_off_until_the_administrator_turns_it_on(self):
        r = self.client.get(self.url)
        self.assertContains(r, "a reviewer can skip any number of documents")
        self.assertContains(self.client.get(reverse("manage_progress")), reverse("manage_settings"))     # in the menu
        for _ in range(3):
            self.skip_current()
        self.assertEqual(workflow.skipped_documents(self.r1).count(), 3)
        dash = self.c1.get(reverse("dashboard"))
        self.assertContains(dash, "Skipped (3)")
        self.assertNotContains(dash, "3 of ")
        self.assertContains(self.c1.get(reverse("workspace")), "Skipped by you (3), still yours")

    def test_turning_the_limit_on_applies_at_once(self):
        self.skip_current()
        r = self.client.post(self.url, {"on": "on", "number": "2"}, follow=True)
        self.assertContains(r, "at most 2 skipped documents at one time")
        self.assertContains(self.c1.get(reverse("dashboard")), "Skipped (1 of 2)")
        self.skip_current()                                                            # the second: allowed
        page = self.c1.get(reverse("workspace"))
        self.assertContains(page, "Skipped by you (2 of 2)")
        self.assertFalse(page.context["can_skip"])
        r = self.skip_current()                                                        # the third: refused
        self.assertContains(r, "which is the limit")
        self.assertEqual(workflow.skipped_documents(self.r1).count(), 2)
        r = self.client.post(self.url, {"number": "2"}, follow=True)                   # box not ticked: off
        self.assertContains(r, "The skip limit is off")
        self.skip_current()
        self.assertEqual(workflow.skipped_documents(self.r1).count(), 3)
        r = self.client.post(self.url, {"on": "on", "number": "1"}, follow=True)       # below what reviewer1 holds
        self.assertContains(r, "More skipped documents than the limit")
        self.assertContains(r, "<b>reviewer1</b> (3)")
        self.assertEqual(workflow.skipped_documents(self.r1).count(), 3)               # nothing was taken away

    def test_a_wrong_number_is_refused_and_changes_nothing(self):
        for bad in ("0", "-3", "1000", "abc", "2.5", ""):
            r = self.client.post(self.url, {"on": "on", "number": bad})
            self.assertEqual(r.status_code, 200, bad)
            self.assertContains(r, "errorlist")
            self.assertIsNone(workflow.skip_limit(), bad)
        self.assertRedirects(self.client.post(self.url, {"number": ""}), self.url)      # off needs no number
        self.assertEqual(Installation.objects.get().skip_limit, 5)

    def test_only_the_administrator_opens_settings(self):
        self.assertRedirects(self.c1.get(self.url), reverse("dashboard"))
        self.assertRedirects(self.c1.post(self.url, {"on": "on", "number": "1"}), reverse("dashboard"))
        self.assertIsNone(workflow.skip_limit())
        self.assertRedirects(Client().get(self.url), reverse("login") + "?next=" + self.url)
