from .permissions import get_profile, is_administrator

def user_context(request):
    """Expose ``profile`` and ``is_administrator`` to every template."""
    return {
        "profile" : get_profile(request.user),
        "is_administrator" : is_administrator(request.user),
        "unread_notifications": _unread(request.user),
    }


def _unread(user):
    """How many alerts this person has not read yet (shown beside the navigation link)."""
    if not user.is_authenticated:
        return 0
    from leaves.models import Notification  # the leaves app depends on core, so import it late

    return Notification.objects.filter(recipient=user, is_read=False).count()
