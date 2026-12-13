"""Resolve public references without changing the view's authorization queryset."""
from uuid import UUID

from django.http import Http404


def reference(value):
    text = str(value)
    if text.isascii() and text.isdecimal() and len(text) <= 18:
        return {'pk': int(text)}
    try:
        key = UUID(text)
    except ValueError:
        raise Http404 from None
    if str(key) != text.lower():
        raise Http404
    return {'public_id': key}


class PublicLookupMixin:
    def get_object(self):
        from rest_framework.generics import get_object_or_404

        queryset = self.filter_queryset(self.get_queryset())
        obj = get_object_or_404(queryset, **reference(self.kwargs['pk']))
        self.check_object_permissions(self.request, obj)
        return obj
