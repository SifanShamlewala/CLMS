"""Password management: change, forgot and reset, and the welcome link for imported staff
(changes request sections 8 and 10, decisions D74).

Reset links use Django's token generator: the token is bound to the user's current password hash and
last login, so it stops working the moment the password changes (single use) and after
``PASSWORD_RESET_TIMEOUT`` seconds (one hour). Nothing about a link is stored in the database.
"""
import hashlib
import logging
import threading

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from core import audit
from core.validation import DomainError

User = get_user_model()
logger = logging.getLogger("vsclms.security")

MISMATCH = "The two passwords don't match."
WRONG_CURRENT = "Your current password is incorrect."
SAME_AS_CURRENT = "Choose a password that is different from your current one."
RESET_LIMIT = 3          # reset emails per address per hour; more are quietly ignored
RESET_WINDOW = 60 * 60


# ------------------------------------------------------------------ validation
def _clean_new_password(user, new, confirm, field="new_password", confirm_field="confirm_password"):
    """Strength and match checks. Returns the new password or raises a DomainError with every problem."""
    errors = {}
    if not new:
        errors[field] = "New password is required."
    else:
        try:
            validate_password(new, user)
        except DjangoValidationError as exc:
            errors[field] = " ".join(exc.messages)
    if not confirm:
        errors[confirm_field] = "Confirm the new password."
    elif new != confirm:
        errors[confirm_field] = MISMATCH
    if errors:
        raise DomainError(errors)
    return new


# ------------------------------------------------------------------ change password
def change_password(*, user, data):
    """A signed-in user changes their own password after proving they know the current one."""
    if not (user.is_authenticated and user.is_active):
        raise PermissionDenied
    current = data.get("current_password") or ""
    new = data.get("new_password") or ""
    confirm = data.get("confirm_password") or ""
    errors = {}
    if not current:
        errors["current_password"] = "Enter your current password."
    elif not user.check_password(current):
        errors["current_password"] = WRONG_CURRENT
    try:
        _clean_new_password(user, new, confirm)
    except DomainError as exc:
        errors.update(exc.errors)
    if not errors and current == new:
        errors["new_password"] = SAME_AS_CURRENT
    if errors:
        raise DomainError(errors)
    with transaction.atomic():
        user.set_password(new)
        user.save(update_fields=["password"])
        # Neither password is ever written to the trail, not even in part.
        audit.record("PASSWORD_CHANGED", actor=user, target=f"User: {user.get_username()}")
    return user


# ------------------------------------------------------------------ reset links
def build_reset_link(user):
    """The one-time link for this user, built on the configured site address."""
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return f"{settings.SITE_URL.rstrip('/')}{reverse('password_reset', args=[uid, token])}"


def _may_reset(user):
    """An active login whose staff profile (if there is one) is also active."""
    if not user.is_active:
        return False
    profile = getattr(user, "profile", None)
    return profile is None or profile.is_active


def user_for_link(uidb64, token):
    """The user a reset link belongs to, or None when it is wrong, used up or expired."""
    try:
        pk = urlsafe_base64_decode(uidb64 or "").decode()
        user = User.objects.get(pk=pk)
    except (TypeError, ValueError, OverflowError, UnicodeDecodeError, User.DoesNotExist):
        return None
    if not _may_reset(user) or not default_token_generator.check_token(user, token or ""):
        return None
    return user


def _dispatch(function):
    """Run the mail sending away from the request when configured, so response time tells nothing."""
    if getattr(settings, "PASSWORD_MAIL_IN_BACKGROUND", False):
        threading.Thread(target=function, daemon=True).start()
    else:
        function()


def _send(subject, body, address):
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [address], fail_silently=False)
    except Exception:  # noqa: BLE001 - a mail problem must not change what the visitor sees
        logger.exception("Could not send a password email")


def _throttled(email):
    key = "pwreset:" + hashlib.sha256(email.lower().encode()).hexdigest()
    cache.add(key, 0, timeout=RESET_WINDOW)
    try:
        return cache.incr(key) > RESET_LIMIT
    except ValueError:  # the entry expired between the two calls
        cache.set(key, 1, timeout=RESET_WINDOW)
        return False


def request_password_reset(*, email):
    """Send a reset link when exactly one active account uses this address.

    Always returns None: the caller shows the same answer whether or not anything was sent, so the page
    never tells a visitor which addresses are registered. Unknown, unusable, shared and over-limit
    requests are only logged.
    """
    address = (email or "").strip()
    try:
        validate_email(address)
    except DjangoValidationError:
        return None
    matches = [u for u in User.objects.filter(email__iexact=address, is_active=True) if _may_reset(u)]
    if len(matches) != 1:
        logger.warning("password reset asked for an address with %s usable accounts", len(matches))
        return None
    if _throttled(address):
        logger.warning("password reset throttled user=%s", matches[0].pk)
        return None
    user = matches[0]
    body = (
        f"Hello {user.get_full_name() or user.get_username()},\n\n"
        "Someone asked to reset the password of your VSCLMS account. Use this link to choose a new one. "
        "It works once and expires in one hour:\n\n"
        f"{build_reset_link(user)}\n\n"
        "If this was not you, ignore this email: your password stays as it is."
    )
    logger.info("password reset link sent user=%s", user.pk)
    _dispatch(lambda: _send("Reset your VSCLMS password", body, user.email))
    return None


def send_welcome(user):
    """The first email of an imported account: the username and a link to choose a password."""
    if not (user.email or "").strip():
        return
    body = (
        f"Hello {user.get_full_name() or user.get_username()},\n\n"
        f"An account was created for you on VSCLMS. Your username is: {user.get_username()}\n\n"
        "Choose your password with this link (it works once and expires in one hour):\n\n"
        f"{build_reset_link(user)}\n\n"
        "If the link has expired, use \"Forgot password?\" on the sign-in page."
    )
    _dispatch(lambda: _send("Your VSCLMS account", body, user.email))


def complete_reset(*, user, data):
    """Set the new password chosen through a valid link. The link dies with the change."""
    new = data.get("new_password") or ""
    confirm = data.get("confirm_password") or ""
    _clean_new_password(user, new, confirm)
    with transaction.atomic():
        user.set_password(new)
        user.save(update_fields=["password"])
        audit.record("PASSWORD_RESET", actor=user, target=f"User: {user.get_username()}")
    return user
