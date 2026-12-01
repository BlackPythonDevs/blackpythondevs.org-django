from allauth.account.internal.flows.login_by_code import LoginCodeVerificationProcess
from allauth.core.internal.httpkit import headed_redirect_response
from allauth.socialaccount.models import SocialAccount
from auditlog.context import set_actor
from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from ambassadors.models import StudentAmbassador
from communities.models import can_manage_community
from community_messages.models import is_leadership, messages_for_leader
from core.models import (
    CustomImage,
    Leader,
    can_manage_corporate_sponsorships,
    can_manage_event_sponsorships,
    is_corporate_sponsor,
    is_council_member,
    is_leadership_or_above,
    is_student,
)
from elections.models import Election
from nominations.models import CouncilNomination, can_nominate
from notifications.models import can_send_notifications
from service_award.models import can_nominate as can_nominate_service_award
from service_award.models import latest_closed_cycle as service_award_latest_closed_cycle

from .discord import is_configured, login_available
from .forms import CouncilProfileForm, DeleteAccountForm, OnboardingForm, ProfileForm
from .models import INVITE_SESSION_KEY, InviteLink


@login_required
def members(request):
    """The member area: profile summary and Discord connection status.

    Council members and above, plus community admins, get a compact
    "command center" instead (issue #174): a preview of the latest messages
    from communities and a grid of quick actions, so leadership work doesn't
    mean scrolling through a stack of panels. Everyone else gets the
    regular member page.
    """
    if request.user.needs_onboarding:
        return redirect("onboarding")

    # The latest election cycle, if one's been set up — drives the Council
    # election panel below (see elections.management.commands.create_election).
    election = Election.objects.order_by("-year").first()

    context = {
        "discord_account": SocialAccount.objects.filter(user=request.user, provider="discord").first(),
        "discord_invite_url": settings.DISCORD_INVITE_URL,
        # Whether connecting actually grants the messaging role, or just links.
        "discord_role_enabled": is_configured(),
        # Whether a Discord OAuth app exists, so the connect flow can run.
        "discord_login_available": login_available(request),
        # Their ambassador application, if they've started one.
        "ambassador_application": StudentAmbassador.objects.filter(user=request.user).first(),
        # Only students can apply, but anyone with an existing application
        # should keep seeing its status.
        "is_student": is_student(request.user),
        # Council/Leadership members get the nominations panel.
        "can_nominate": can_nominate(request.user),
        # Leadership Council + Executor get the service award panel.
        "can_nominate_service_award": can_nominate_service_award(request.user),
        # The service award's "See all nominations" link stays hidden while a
        # cycle's nomination window is open (it runs to the end of the year —
        # see `service_award.models.window_closed_for`); once a cycle closes
        # and received nominations, the link opens the newest such cycle.
        "service_award_closed_year": service_award_latest_closed_cycle(),
        # Council members get the election panel; only they can be candidates.
        "is_council_member": is_council_member(request.user),
        "current_election": election,
        "can_write_candidacy_statement": election is not None and election.phase == Election.NOMINATING,
        # Staff, Executors, Sponsors, and Community Partners get the notifications panel.
        "can_send_notifications": can_send_notifications(request.user),
        # Community admins get a link to their console + compose form.
        "can_manage_communities": can_manage_community(request.user),
        # Event sponsorships (money out) and corporate sponsors (money in) are
        # separate processes, each with its own console and permissions.
        "can_manage_event_sponsorships": can_manage_event_sponsorships(request.user),
        "can_manage_corporate_sponsorships": can_manage_corporate_sponsorships(request.user),
        # Members representing a corporate sponsor get a link to its read-only page.
        "is_corporate_sponsor": is_corporate_sponsor(request.user),
        # Leadership members get a link to messages sent to them.
        "is_leadership_member": is_leadership(request.user),
        # Leadership Council + Executor get the meeting-minutes console.
        "can_manage_meetings": is_leadership_or_above(request.user),
    }

    if is_leadership_or_above(request.user) or can_manage_community(request.user):
        # A few of the newest messages reach the preview; the inbox link
        # covers the rest.
        context["recent_messages"] = messages_for_leader(request.user)[:4]
        return render(request, "users/command_center.html", context)

    return render(request, "users/members.html", context)


def _leader_for_roster(user):
    """The `Leader` roster entry for a Leadership-and-above member, so they can
    set their own photo and affiliations. Returns the saved entry if there is
    one, otherwise an unsaved one for the form to fill in (None for everyone
    else). Council members land on the roster as Council; Executor group
    members land as Executor. See `_save_roster_entry` for when it's saved.
    """
    if not is_leadership_or_above(user):
        return None
    existing = Leader.objects.filter(user=user).first()
    if existing:
        return existing
    role = Leader.COUNCIL if is_council_member(user) else Leader.EXECUTOR
    return Leader(user=user, role=role)


def _save_roster_entry(leader, user):
    """Save a roster entry, naming a new one after the user's display name.

    A member with no display name is skipped (None) rather than listed publicly
    under their email address.
    """
    if not leader.pk:
        if not user.display_name:
            return None
        leader.name = user.display_name
    leader.save()
    return leader


def _finalize_pending_nomination(user, leader, request):
    """If `user` accepted a council nomination and is still finishing
    onboarding, hand their now-saved `Leader` roster entry to the nomination
    so it can draft the announcement and notify the onboarding team once a
    photo is present. No-op for anyone who didn't arrive via a nomination.
    """
    nomination = CouncilNomination.objects.filter(
        invite_link__accepted_by=user,
        status=CouncilNomination.ACCEPTED_PENDING_ONBOARDING,
    ).first()
    if nomination is not None:
        nomination.complete_onboarding(leader, request)


def _notification_rows(form):
    """Pairs each topic's email/app checkboxes so the template can lay them out
    side by side instead of as two separate lists (see issue #35).
    """
    return zip(form["communication_preferences"], form["app_communication_preferences"])


@login_required
def onboarding(request):
    """One-time new-member survey. Leadership and above also add a photo and affiliations."""
    leader = _leader_for_roster(request.user)

    if request.method == "POST":
        form = OnboardingForm(request.POST, instance=request.user)
        council_form = CouncilProfileForm(request.POST, request.FILES, instance=leader) if leader else None

        if form.is_valid() and (council_form is None or council_form.is_valid()):
            user = form.save(commit=False)
            user.onboarding_completed_at = timezone.now()
            user.save()

            if council_form is not None:
                council_leader = council_form.save(commit=False)
                photo_file = council_form.cleaned_data.get("photo")
                if photo_file:
                    council_leader.photo = CustomImage.objects.create(title=photo_file.name, file=photo_file)
                council_leader = _save_roster_entry(council_leader, user)
                if council_leader:
                    _finalize_pending_nomination(user, council_leader, request)

            messages.success(request, "Thanks — your profile is all set.")
            return redirect("members")
    else:
        form = OnboardingForm(instance=request.user)
        council_form = CouncilProfileForm(instance=leader) if leader else None

    return render(
        request,
        "users/onboarding.html",
        {"form": form, "council_form": council_form, "notification_rows": _notification_rows(form)},
    )


@login_required
def profile(request):
    """Lets a signed-in member update their name and onboarding answers anytime,
    not just on the one-time onboarding survey. Leadership and above also get
    the social links fields (see `core.models.is_leadership_or_above`) and, for
    their spot on the public leadership roster, a photo and affiliations.
    """
    include_social = is_leadership_or_above(request.user)
    leader = _leader_for_roster(request.user)

    if request.method == "POST":
        form = ProfileForm(request.POST, instance=request.user, include_social=include_social)
        council_form = CouncilProfileForm(request.POST, request.FILES, instance=leader) if leader else None
        if form.is_valid() and (council_form is None or council_form.is_valid()):
            form.save()
            if council_form is not None:
                roster_leader = council_form.save(commit=False)
                photo_file = council_form.cleaned_data.get("photo")
                if photo_file:
                    roster_leader.photo = CustomImage.objects.create(title=photo_file.name, file=photo_file)
                roster_leader = _save_roster_entry(roster_leader, request.user)
                if roster_leader:
                    _finalize_pending_nomination(request.user, roster_leader, request)
            messages.success(request, "Your profile has been updated.")
            return redirect("members")
    else:
        form = ProfileForm(instance=request.user, include_social=include_social)
        council_form = CouncilProfileForm(instance=leader) if leader else None

    return render(
        request,
        "users/profile.html",
        {"form": form, "council_form": council_form, "notification_rows": _notification_rows(form)},
    )


@login_required
def delete_account(request):
    """Lets a member delete their own account (issue #143).

    The member types their email address to confirm, then the account and its
    related records go away and they're signed out immediately. Staff and
    superusers are excluded: those accounts manage CMS content and other
    members, and deleting the last one can lock everyone out.
    """
    if request.user.is_staff or request.user.is_superuser:
        messages.error(request, "Staff accounts can't be deleted here — ask another maintainer to remove it.")
        return redirect("members")

    if request.method == "POST":
        form = DeleteAccountForm(request.POST, user=request.user)
        if form.is_valid():
            user = request.user
            # Auditlog would attribute everything deleted here (including the
            # deletion of the account itself) to the account being deleted,
            # leaving a dangling actor foreign key. Clear the actor first so
            # the audit trail records the deletion anonymously, then null out
            # any residual references.
            with set_actor(None):
                user.delete()
            LogEntry.objects.filter(actor_id=user.pk).update(actor=None, actor_email="")
            logout(request)
            # Session is flushed by logout, so a flash message wouldn't
            # survive the redirect — render the goodbye page directly.
            return render(request, "users/account_deleted.html")
    else:
        form = DeleteAccountForm(user=request.user)

    return render(request, "users/account_delete.html", {"form": form})


def invite_accept(request, token):
    """Landing page for an invite link.

    An email-locked invite is confirmed directly here: accepting applies its groups
    to the (found-or-created) account for that email, then hands off to allauth's
    own login-by-code flow — same as an existing member signing up again in
    users.forms.SignupForm.

    A general-purpose signup link (no fixed email) instead hands off to the normal
    signup form, stashing its token in the session — SignupForm applies this
    invite's groups once that form finds or creates an account, whichever email
    the visitor enters.
    """
    invite = get_object_or_404(InviteLink, token=token)

    if not invite.is_valid:
        return render(request, "users/invite_accept.html", {"invite": invite, "invalid": True})

    if not invite.email:
        request.session[INVITE_SESSION_KEY] = invite.token
        return redirect("account_signup")

    if request.method == "POST":
        user = invite.accept(request)
        nomination = CouncilNomination.objects.filter(invite_link=invite).first()
        if nomination is not None and nomination.status == CouncilNomination.CONFIRMATION_SENT:
            nomination.mark_accepted_pending_onboarding()
        LoginCodeVerificationProcess.initiate(request=request, user=user, email=invite.email)
        return headed_redirect_response("account_confirm_login_code")

    return render(request, "users/invite_accept.html", {"invite": invite, "invalid": False})
