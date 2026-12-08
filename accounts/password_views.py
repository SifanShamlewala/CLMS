"""Change password, forgot password and reset (changes request sections 8 and 10). Plain HTML forms."""
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.validation import DomainError

from . import passwords

SENT_MESSAGE = (
    "If that email address belongs to an account, a reset link is on its way. "
    "The link works once and expires in one hour."
)


@login_required
@require_http_methods(["GET", "POST"])
def password_change(request):
    if request.method == "POST":
        try:
            passwords.change_password(user=request.user, data=request.POST)
        except DomainError as exc:
            return render(request, "accounts/password_change.html", {"errors": exc.errors})
        update_session_auth_hash(request, request.user)  # stay signed in on this browser
        messages.success(request, "Your password was changed.")
        return redirect("password_change")
    return render(request, "accounts/password_change.html", {"errors": {}})


@never_cache
@require_http_methods(["GET", "POST"])
def forgot_password(request):
    if request.user.is_authenticated:
        return redirect("password_change")
    if request.method == "POST":
        email = request.POST.get("email", "")
        passwords.request_password_reset(email=email)
        return redirect("forgot_password_sent")
    return render(request, "accounts/forgot_password.html", {"values": {}})


@never_cache
@require_http_methods(["GET"])
def forgot_password_sent(request):
    return render(request, "accounts/forgot_password_sent.html", {"sent_message": SENT_MESSAGE})


@never_cache
@require_http_methods(["GET", "POST"])
def password_reset(request, uidb64, token):
    user = passwords.user_for_link(uidb64, token)
    if user is None:
        response = render(request, "accounts/reset_invalid.html", status=200)
    elif request.method == "POST":
        try:
            passwords.complete_reset(user=user, data=request.POST)
        except DomainError as exc:
            response = render(request, "accounts/password_reset.html", {"errors": exc.errors})
        else:
            messages.success(request, "Your password was changed. Sign in with the new password.")
            return redirect("login")
    else:
        response = render(request, "accounts/password_reset.html", {"errors": {}})
    # The token is in the address, so no other site may ever see it. "same-origin" does that and still lets the
    # browser send a real Origin with the form: "no-referrer" makes browsers send "Origin: null", which Django's
    # CSRF check rightly rejects.
    response["Referrer-Policy"] = "same-origin"
    return response
