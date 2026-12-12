"""Handle the same checkout exactly once, including concurrent submissions."""
from hashlib import sha256
import json
from uuid import UUID

from django.db import transaction
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from orders.models import CheckoutRequest


def fingerprint(request):
    if 'order_payload' in request.data:
        try:
            data = json.loads(request.data['order_payload'])
        except (ValueError, TypeError):
            raise ValidationError({'order_payload': 'Invalid order details.'})
    else:
        data = {k: v for k, v in request.data.items() if k not in request.FILES}
    digest = sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode())
    for name, upload in sorted(request.FILES.items()):
        if upload.size > 5 * 1024 * 1024:
            raise ValidationError({name: 'Choose an image up to 5 MiB.'})
        digest.update(name.encode())
        for chunk in upload.chunks():
            digest.update(chunk)
        upload.seek(0)
    return digest.hexdigest()


def create_once(view, request, key):
    try:
        key = UUID(key)
    except (TypeError, ValueError):
        raise ValidationError({'detail': 'Invalid checkout identifier.'})
    digest = fingerprint(request)
    with transaction.atomic():
        # A competing insert waits for commit. Validation errors roll back the claim.
        record, fresh = CheckoutRequest.objects.get_or_create(
            customer=request.user, key=key, defaults={'digest': digest})
        if not fresh:
            if record.digest != digest or record.order_id is None:
                return Response({'detail': 'This checkout already has different details.'}, status=409)
            order_id = record.order_id
        else:
            serializer = view.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            view.perform_create(serializer)
            order = record.order = serializer.instance
            record.save(update_fields=['order'])
            order_id = order.pk
    if request.query_params.get('confirmation') == 'id':
        return Response({'id': order_id}, status=201 if fresh else 200)
    if not fresh:
        order = record.order
    return Response(view.get_serializer(order).data, status=201 if fresh else 200)
