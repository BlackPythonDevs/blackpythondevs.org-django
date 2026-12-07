from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.conf import settings
from django.urls import reverse
from django.utils.translation import gettext_lazy as _


class AccountAdapter(DefaultAccountAdapter):
    """Derives a username from the email, since signup only collects email."""

    error_messages = {
        **DefaultAccountAdapter.error_messages,
        "too_many_login_attempts": _("Too many sign-in attempts. Please wait a few minutes and try again."),
    }

    def is_open_for_signup(self, request):
        return getattr(settings, "ACCOUNT_ALLOW_SIGNUPS", True)

    def populate_username(self, request, user):
        if not user.username:
            base = (user.email or "").split("@")[0] or "member"
            user.username = self.generate_unique_username([base])

    def send_mail(self, template_prefix, email, context):
        # allauth's login-by-code email template otherwise receives only the
        # one-time code. Add an absolute URL for the existing confirmation page
        # so members can use the emailed link instead of transcribing it. The
        # pending login state stays bound to this browser session; a fragment
        # keeps the code out of HTTP access logs and server URLs.
        if template_prefix == "account/email/login_code" and "request" in context:
            context = {
                **context,
                "login_url": context["request"].build_absolute_uri(reverse("account_confirm_login_code")),
            }
        super().send_mail(template_prefix, email, context)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """Keeps Discord connect-only.

    Members sign up with an emailed code; Discord is something they link
    afterwards to receive the messaging role. Returning False here means an
    unrecognised Discord login cannot create an account — the OAuth flow only
    succeeds as `connect` from an already signed-in member.
    """

    def is_open_for_signup(self, request, sociallogin):
        return False