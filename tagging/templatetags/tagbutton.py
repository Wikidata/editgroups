from django import template

register = template.Library()


@register.simple_tag
def filter_options(results, filters):
    """Offer values from this page without querying all users or tags."""
    filters = filters or {}
    users = set()
    tools = {}
    tags = {}
    for batch in results:
        users.add(batch['author'])
        tool = batch['tool']
        tools[tool['shortid']] = tool['name']
        for tag in batch['sorted_tags']:
            if tag['display_name']:
                tags[tag['id']] = tag['display_name']

    # Keep active filters editable even when there are no matching batches.
    if filters.get('tool'):
        tools.setdefault(filters['tool'], filters['tool'])
    for tag in filters.get('tags', []):
        tags.setdefault(tag, tag)
    return {
        'users': sorted(users),
        'tools': sorted(tools.items(), key=lambda item: item[1]),
        'tags': sorted(tags.items(), key=lambda item: item[1]),
    }
