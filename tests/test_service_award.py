"""Community Service Award nominations: who can nominate, and what a
nominator can do after.

Access is gated on the Leadership Council / Executor groups (see
`core.models.is_leadership_or_above`) — not on model permissions, because
those groups deliberately carry none. A signed-in member who isn't in
leadership gets a 403, not a login redirect.
"""

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.utils import timezone

from core.models import COUNCIL_GROUP_NAME, EXECUTOR_GROUP_NAME
from service_award import views as service_award_views
from service_award.models import ServiceAwardNomination, ServiceAwardRecipient, current_award_year

pytestmark = pytest.mark.django_db


@pytest.fixture
def window_closed(monkeypatch):
    """Treat every cycle's nomination window as shut.

    The list for the current cycle is hidden until the year ends (see
    `window_closed_for`), so tests that exercise the list itself opt into
    this; the hiding behaviour gets its own tests below.
    """
    monkeypatch.setattr(service_award_views, "window_closed_for", lambda award_year: True)


@pytest.fixture(autouse=True)
def leadership_groups(db):
    # The data migration creates these in the real DB; ensure they exist for
    # the in-memory test DB too.
    Group.objects.get_or_create(name=COUNCIL_GROUP_NAME)
    Group.objects.get_or_create(name=EXECUTOR_GROUP_NAME)


def make_user(username, group=None, **kwargs):
    # Already onboarded: these fixtures exercise leadership access, not the
    # onboarding survey that would otherwise redirect a fresh account.
    kwargs.setdefault("onboarding_completed_at", timezone.now())
    user = get_user_model().objects.create_user(
        username=username, email=f"{username}@example.com", password="pw", **kwargs
    )
    if group:
        user.groups.add(Group.objects.get(name=group))
    return user


@pytest.fixture
def council_member(db):
    return make_user("councilor", COUNCIL_GROUP_NAME, display_name="Cee Member")


@pytest.fixture
def executor(db):
    return make_user("executor", EXECUTOR_GROUP_NAME, display_name="Ex Ecutor")


@pytest.fixture
def plain_member(db):
    return make_user("member")


@pytest.fixture
def superuser(db):
    return get_user_model().objects.create_superuser(username="root", email="root@example.com", password="pw")


def make_nomination(nominator, **kwargs):
    defaults = {
        "nominee_name": "Nia Nominee",
        "nominee_email": "nia@example.com",
        "statement": "She's been running the mentorship circle for two years.",
        "award_year": current_award_year(),
    }
    defaults.update(kwargs)
    return ServiceAwardNomination.objects.create(nominator=nominator, **defaults)


FORM_DATA = {
    "nominee_name": "Nia Nominee",
    "nominee_email": "nia@example.com",
    "nominee_url": "https://github.com/nia",
    "statement": "She's been running the mentorship circle for two years.",
    "contributions": "Mentorship circle, two PyCon talks.",
}


@pytest.mark.usefixtures("window_closed")
class TestAccess:
    @pytest.mark.parametrize("path", ["/leadership/service-award/", "/leadership/service-award/new/"])
    def test_anonymous_is_redirected_to_login(self, client, path):
        response = client.get(path)
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    @pytest.mark.parametrize("path", ["/leadership/service-award/", "/leadership/service-award/new/"])
    def test_member_outside_leadership_is_forbidden(self, client, plain_member, path):
        client.force_login(plain_member)
        # 403, not a login redirect: they're signed in, they just aren't leadership.
        assert client.get(path).status_code == 403

    @pytest.mark.parametrize("fixture", ["council_member", "executor", "superuser"])
    def test_council_and_executors_get_in(self, client, request, fixture):
        client.force_login(request.getfixturevalue(fixture))
        assert client.get("/leadership/service-award/").status_code == 200


class TestNominate:
    def test_leader_can_submit_a_nomination(self, client, executor):
        client.force_login(executor)
        response = client.post("/leadership/service-award/new/", FORM_DATA)
        assert response.status_code == 302
        assert response["Location"] == "/leadership/service-award/"

        nomination = ServiceAwardNomination.objects.get()
        assert nomination.nominator == executor
        assert nomination.nominee_name == "Nia Nominee"
        assert nomination.status == ServiceAwardNomination.SUBMITTED
        assert nomination.award_year == current_award_year()

    def test_duplicate_nomination_is_a_form_error_not_a_crash(self, client, executor):
        make_nomination(executor)
        client.force_login(executor)
        response = client.post("/leadership/service-award/new/", FORM_DATA)
        assert response.status_code == 200
        assert "already nominated this person" in response.content.decode()
        assert ServiceAwardNomination.objects.count() == 1

    def test_two_leaders_may_nominate_the_same_person(self, client, executor, council_member):
        make_nomination(executor)
        client.force_login(council_member)
        response = client.post("/leadership/service-award/new/", FORM_DATA)
        assert response.status_code == 302
        assert ServiceAwardNomination.objects.filter(nominee_email="nia@example.com").count() == 2

    def test_executor_is_not_eligible(self, client, executor):
        other_executor = make_user("other-executor", EXECUTOR_GROUP_NAME, display_name="Other Executor")
        client.force_login(executor)
        response = client.post(
            "/leadership/service-award/new/",
            FORM_DATA | {"nominee_email": other_executor.email},
        )
        assert response.status_code == 200
        assert "eligible for this award" in response.content.decode()
        assert ServiceAwardNomination.objects.count() == 0

    def test_council_member_is_eligible_and_gets_matched_by_email(self, client, executor, council_member):
        client.force_login(executor)
        response = client.post(
            "/leadership/service-award/new/",
            FORM_DATA | {"nominee_email": council_member.email},
        )
        assert response.status_code == 302
        assert ServiceAwardNomination.objects.get().nominee_user == council_member

    def test_nominee_user_field_is_not_on_the_form(self, client, executor):
        client.force_login(executor)
        html = client.get("/leadership/service-award/new/").content.decode()
        assert "nominee_user" not in html
        assert "Their site account" not in html

    def test_recipient_admin_form_links_recipient_user_by_email(self, db):
        """Recording a winner in the admin links their account by email
        (issue #144), so the exclusion check also matches by account."""
        from service_award.admin import ServiceAwardRecipientForm

        recipient_user = get_user_model().objects.create_user(username="nia", email="Nia@Example.com", password="pw")
        form = ServiceAwardRecipientForm(
            data={
                "recipient_name": "Nia Nominee",
                "recipient_email": "nia@example.com",
                "award_year": current_award_year() - 1,
                "notes": "",
            }
        )
        assert form.is_valid(), form.errors
        recipient = form.save()
        assert recipient.recipient_user == recipient_user

    def test_previous_recipient_is_not_eligible(self, client, executor):
        ServiceAwardRecipient.objects.create(
            recipient_name="Nia Nominee", recipient_email="nia@example.com", award_year=current_award_year() - 1
        )
        client.force_login(executor)
        response = client.post("/leadership/service-award/new/", FORM_DATA)
        assert response.status_code == 200
        assert "already received the Community Service Award" in response.content.decode()
        assert ServiceAwardNomination.objects.count() == 0

    def test_resubmitting_a_withdrawn_nomination_asks_for_confirmation(self, client, executor):
        withdrawn = make_nomination(executor, status=ServiceAwardNomination.WITHDRAWN)
        client.force_login(executor)

        response = client.post("/leadership/service-award/new/", FORM_DATA)
        assert response.status_code == 200
        assert "withdrew a nomination for this person earlier this cycle" in response.content.decode()
        assert "Yes, reinstate my nomination" in response.content.decode()
        # No new record, and the withdrawn one is untouched until confirmed.
        assert ServiceAwardNomination.objects.count() == 1
        withdrawn.refresh_from_db()
        assert withdrawn.status == ServiceAwardNomination.WITHDRAWN

    def test_resubmitting_shows_other_active_nominators_for_the_same_person(self, client, executor, council_member):
        make_nomination(executor, status=ServiceAwardNomination.WITHDRAWN)
        make_nomination(council_member)
        client.force_login(executor)

        response = client.post("/leadership/service-award/new/", FORM_DATA)
        assert response.status_code == 200
        assert "Also nominated by" in response.content.decode()
        assert str(council_member) in response.content.decode()

    def test_confirming_reinstates_the_withdrawn_nomination_without_a_new_record(self, client, executor):
        withdrawn = make_nomination(executor, status=ServiceAwardNomination.WITHDRAWN)
        client.force_login(executor)

        response = client.post(
            "/leadership/service-award/new/",
            FORM_DATA | {"statement": "Updated case.", "reinstate": "true"},
        )
        assert response.status_code == 302
        assert ServiceAwardNomination.objects.count() == 1
        withdrawn.refresh_from_db()
        assert withdrawn.status == ServiceAwardNomination.SUBMITTED
        assert withdrawn.statement == "Updated case."


class TestListView:
    @pytest.mark.usefixtures("window_closed")
    def test_list_shows_only_the_selected_cycle(self, client, executor):
        make_nomination(executor, nominee_name="This Year")
        make_nomination(
            executor,
            nominee_name="Last Year",
            nominee_email="last@example.com",
            award_year=current_award_year() - 1,
        )
        client.force_login(executor)

        html = client.get("/leadership/service-award/").content.decode()
        assert "This Year" in html
        assert "Last Year" not in html

        html = client.get(f"/leadership/service-award/?year={current_award_year() - 1}").content.decode()
        assert "Last Year" in html

    @pytest.mark.usefixtures("window_closed")
    def test_bad_year_falls_back_to_the_current_cycle(self, client, executor):
        make_nomination(executor, nominee_name="This Year")
        client.force_login(executor)
        html = client.get("/leadership/service-award/?year=nonsense").content.decode()
        assert "This Year" in html

    @pytest.mark.usefixtures("window_closed")
    def test_withdrawn_nominations_are_hidden_from_the_main_table(self, client, executor):
        make_nomination(executor, nominee_name="Still In It")
        make_nomination(
            executor,
            nominee_name="Withdrawn One",
            nominee_email="withdrawn@example.com",
            status=ServiceAwardNomination.WITHDRAWN,
        )
        client.force_login(executor)
        response = client.get("/leadership/service-award/")
        html = response.content.decode()
        assert "Still In It" in html
        # Not in the main nominee table — only the withdrawn/reinstate
        # section below it (see TestReinstate).
        nominee_names = [group["nominee_name"] for group in response.context["nominee_groups"]]
        assert "Withdrawn One" not in nominee_names

    @pytest.mark.usefixtures("window_closed")
    def test_nominations_for_the_same_email_are_grouped(self, client, executor, council_member):
        make_nomination(executor, nominee_name="Nia Nominee", nominee_email="nia@example.com")
        make_nomination(council_member, nominee_name="Nia Nominee", nominee_email="NIA@example.com")
        make_nomination(executor, nominee_name="Other Person", nominee_email="other@example.com")
        client.force_login(executor)

        response = client.get("/leadership/service-award/")
        groups = {group["nominee_email"].lower(): group for group in response.context["nominee_groups"]}
        assert len(groups["nia@example.com"]["nominations"]) == 2
        assert len(groups["other@example.com"]["nominations"]) == 1
        assert "2 nominations" in response.content.decode()

    def test_current_cycles_list_is_hidden_until_the_window_closes(self, client, executor):
        # No `window_closed` fixture: the real rule applies, and the current
        # year's window doesn't shut until 31 December.
        make_nomination(executor, nominee_name="Still Collecting")
        client.force_login(executor)

        response = client.get("/leadership/service-award/")
        assert response.status_code == 302
        assert response["Location"] == "/leadership/service-award/new/"

        # Past cycles are closed, so they stay browsable.
        make_nomination(
            executor,
            nominee_name="Closed Cycle",
            nominee_email="closed@example.com",
            award_year=current_award_year() - 1,
        )
        html = client.get(f"/leadership/service-award/?year={current_award_year() - 1}").content.decode()
        assert "Closed Cycle" in html

    def test_future_cycles_list_is_hidden_too(self, client, executor):
        make_nomination(executor, nominee_name="Time Traveller", award_year=current_award_year() + 1)
        client.force_login(executor)
        response = client.get(f"/leadership/service-award/?year={current_award_year() + 1}")
        assert response.status_code == 302


class TestEditAndWithdraw:
    def test_nominator_can_edit_their_own_open_nomination(self, client, executor):
        nomination = make_nomination(executor)
        client.force_login(executor)
        response = client.post(
            f"/leadership/service-award/{nomination.pk}/edit/",
            FORM_DATA | {"statement": "Updated reasoning."},
        )
        assert response.status_code == 302
        nomination.refresh_from_db()
        assert nomination.statement == "Updated reasoning."

    @pytest.mark.parametrize(
        "status,actor",
        [
            (ServiceAwardNomination.SUBMITTED, "council_member"),
            (ServiceAwardNomination.ACCEPTED, "executor"),
        ],
        ids=["someone_elses_nomination", "own_decided_nomination"],
    )
    def test_edit_is_forbidden(self, client, request, executor, status, actor):
        nomination = make_nomination(executor, status=status)
        client.force_login(request.getfixturevalue(actor))
        assert client.get(f"/leadership/service-award/{nomination.pk}/edit/").status_code == 403

    def test_nominator_can_withdraw_and_the_record_survives(self, client, executor):
        nomination = make_nomination(executor)
        client.force_login(executor)
        response = client.post(f"/leadership/service-award/{nomination.pk}/withdraw/")
        assert response.status_code == 302
        nomination.refresh_from_db()
        assert nomination.status == ServiceAwardNomination.WITHDRAWN

    def test_withdraw_rejects_someone_elses_nomination(self, client, executor, council_member):
        nomination = make_nomination(executor)
        client.force_login(council_member)
        assert client.post(f"/leadership/service-award/{nomination.pk}/withdraw/").status_code == 403
        nomination.refresh_from_db()
        assert nomination.status == ServiceAwardNomination.SUBMITTED


@pytest.mark.usefixtures("window_closed")
class TestReinstate:
    def test_nominator_can_reinstate_their_own_withdrawn_nomination(self, client, executor):
        nomination = make_nomination(executor, status=ServiceAwardNomination.WITHDRAWN)
        client.force_login(executor)
        response = client.post(f"/leadership/service-award/{nomination.pk}/reinstate/")
        assert response.status_code == 302
        nomination.refresh_from_db()
        assert nomination.status == ServiceAwardNomination.SUBMITTED

    def test_superuser_can_reinstate_anyones_withdrawn_nomination(self, client, executor, superuser):
        nomination = make_nomination(executor, status=ServiceAwardNomination.WITHDRAWN)
        client.force_login(superuser)
        response = client.post(f"/leadership/service-award/{nomination.pk}/reinstate/")
        assert response.status_code == 302
        nomination.refresh_from_db()
        assert nomination.status == ServiceAwardNomination.SUBMITTED

    def test_another_leader_cannot_reinstate_someone_elses_nomination(self, client, executor, council_member):
        nomination = make_nomination(executor, status=ServiceAwardNomination.WITHDRAWN)
        client.force_login(council_member)
        assert client.post(f"/leadership/service-award/{nomination.pk}/reinstate/").status_code == 403
        nomination.refresh_from_db()
        assert nomination.status == ServiceAwardNomination.WITHDRAWN

    def test_open_nomination_cannot_be_reinstated(self, client, executor):
        nomination = make_nomination(executor)
        client.force_login(executor)
        assert client.post(f"/leadership/service-award/{nomination.pk}/reinstate/").status_code == 403

    def test_a_past_cycles_withdrawn_nomination_cannot_be_reinstated(self, client, executor):
        nomination = make_nomination(
            executor, status=ServiceAwardNomination.WITHDRAWN, award_year=current_award_year() - 1
        )
        client.force_login(executor)
        assert client.post(f"/leadership/service-award/{nomination.pk}/reinstate/").status_code == 403

    def test_list_page_shows_withdrawn_section_for_the_current_cycle(self, client, executor, council_member):
        make_nomination(executor, nominee_name="My Withdrawn Pick", status=ServiceAwardNomination.WITHDRAWN)
        make_nomination(
            council_member,
            nominee_name="Someone Elses Pick",
            nominee_email="someone-else@example.com",
            status=ServiceAwardNomination.WITHDRAWN,
        )
        client.force_login(executor)

        html = client.get("/leadership/service-award/").content.decode()
        assert "My Withdrawn Pick" in html
        # Not a superuser, and executor isn't nominating this person too, so
        # an unrelated leader's withdrawal stays out of view.
        assert "Someone Elses Pick" not in html

    def test_list_page_shows_a_collated_withdrawal_for_someone_youre_also_nominating(
        self, client, executor, council_member
    ):
        # executor is actively backing "Nia Nominee"; council_member's
        # withdrawn nomination for the same person should show up for
        # executor too — it's the same nominee, collated by email — but
        # without a Reinstate button, since it's not executor's to bring back.
        make_nomination(executor, nominee_name="Nia Nominee", nominee_email="nia@example.com")
        make_nomination(
            council_member,
            nominee_name="Nia Nominee",
            nominee_email="NIA@example.com",
            status=ServiceAwardNomination.WITHDRAWN,
        )
        client.force_login(executor)

        html = client.get("/leadership/service-award/").content.decode()
        assert "Withdrawn —" in html
        assert "nominated by Cee Member" in html
        assert "Reinstate</button>" not in html

    def test_list_page_withdrawn_section_shows_everyone_to_a_superuser(self, client, executor, superuser):
        make_nomination(executor, nominee_name="Someone Elses Pick", status=ServiceAwardNomination.WITHDRAWN)
        client.force_login(superuser)

        html = client.get("/leadership/service-award/").content.decode()
        assert "Someone Elses Pick" in html

    def test_list_page_withdrawn_section_is_absent_for_a_past_cycle(self, client, executor):
        make_nomination(
            executor,
            nominee_name="Old Withdrawn Pick",
            status=ServiceAwardNomination.WITHDRAWN,
            award_year=current_award_year() - 1,
        )
        client.force_login(executor)

        html = client.get(f"/leadership/service-award/?year={current_award_year() - 1}").content.decode()
        assert "Withdrawn —" not in html


class TestDetailView:
    @pytest.mark.parametrize(
        "status,expected_phrase",
        [
            (ServiceAwardNomination.SUBMITTED, "Withdraw this nomination"),
            (ServiceAwardNomination.WITHDRAWN, "Reinstate this nomination"),
        ],
        ids=["open_nomination_shows_withdraw", "withdrawn_nomination_shows_reinstate"],
    )
    def test_action_button_only_shows_for_the_nominator(
        self, client, executor, council_member, status, expected_phrase
    ):
        nomination = make_nomination(executor, status=status)

        client.force_login(executor)
        assert expected_phrase in client.get(f"/leadership/service-award/{nomination.pk}/").content.decode()

        client.force_login(council_member)
        assert expected_phrase not in client.get(f"/leadership/service-award/{nomination.pk}/").content.decode()

    def test_detail_page_lists_other_support_for_the_same_nominee(self, client, executor, council_member):
        first = make_nomination(executor)
        make_nomination(council_member)
        client.force_login(executor)

        html = client.get(f"/leadership/service-award/{first.pk}/").content.decode()
        assert "Other nominations" in html
        assert str(council_member) in html


class TestMemberArea:
    @pytest.mark.parametrize(
        "actor,should_see",
        [("executor", True), ("plain_member", False)],
        ids=["leader_sees_panel", "other_member_does_not"],
    )
    def test_service_award_panel_visibility(self, client, request, actor, should_see):
        client.force_login(request.getfixturevalue(actor))
        content = client.get("/members/").content.decode()
        assert ("Community Service Award" in content) == should_see

    def test_see_all_nominations_link_is_hidden_until_a_window_closes(self, client, executor):
        # Only this year's nominations exist, and that window doesn't shut
        # until 31 December — so there's nothing to link to yet.
        make_nomination(executor)
        client.force_login(executor)

        content = client.get("/members/").content.decode()
        assert "Nominate someone" in content  # the panel itself stays
        assert "/leadership/service-award/?year=" not in content

    def test_see_all_nominations_link_appears_once_a_cycle_closes(self, client, executor):
        # A closed cycle with nominations: the link shows and opens it.
        make_nomination(executor, award_year=current_award_year() - 1)
        client.force_login(executor)

        content = client.get("/members/").content.decode()
        assert f"/leadership/service-award/?year={current_award_year() - 1}" in content
