from django import template
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist

register = template.Library()


@register.filter
def wiki_username(user):
    """Return the Wikimedia display name when available."""
    if not user or not user.is_authenticated:
        return ''
    try:
        social_auth = user.social_auth.get(provider='mediawiki')
    except (ObjectDoesNotExist, MultipleObjectsReturned):
        return user.get_username()
    userinfo = social_auth.extra_data.get('userinfo')
    name = userinfo.get('name') if isinstance(userinfo, dict) else None
    return name if isinstance(name, str) and name else user.get_username()
