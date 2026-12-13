"""Handle the same checkout exactly once, including concurrent submissions."""
from hashlib import sha256
import json
from uuid import UUID

from django.db import connection, transaction
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from config.receipts import MAX_RECEIPT_BYTES, RECEIPT_TOO_LARGE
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
        if upload.size > MAX_RECEIPT_BYTES:
            raise ValidationError({name: [RECEIPT_TOO_LARGE]})
        digest.update(name.encode())
        for chunk in upload.chunks():
            digest.update(chunk)
        upload.seek(0)
    return digest.hexdigest()


def _claim_checkout(customer, key, digest):
    """Claim a new key in one round trip inside the checkout transaction."""
    if connection.vendor != 'postgresql':
        return CheckoutRequest.objects.get_or_create(
            customer=customer, key=key, defaults={'digest': digest})

    # A concurrent insert waits for the winner. On rollback we can claim
    # the key. On commit a new READ COMMITTED statement sees its order.
    with connection.cursor() as cursor:
        cursor.execute(
            'INSERT INTO orders_checkoutrequest (customer_id, key, digest) '
            'VALUES (%s, %s, %s) ON CONFLICT (customer_id, key) DO NOTHING RETURNING id',
            [customer.pk, key, digest],
        )
        row = cursor.fetchone()
    if row:
        return CheckoutRequest(pk=row[0]), True
    return CheckoutRequest.objects.get(customer=customer, key=key), False


def create_once(view, request, key):
    try:
        key = UUID(key)
    except (TypeError, ValueError):
        raise ValidationError({'detail': 'Invalid checkout identifier.'})
    digest = fingerprint(request)
    with transaction.atomic():
        record, fresh = _claim_checkout(request.user, key, digest)
        if not fresh:
            if record.digest != digest or record.order_id is None:
                return Response({'detail': 'This checkout already has different details.'}, status=409)
            order_id = record.order_id
        else:
            context = view.get_serializer_context()
            context["checkout_id_only"] = request.query_params.get("confirmation") in ("id", "uuid")
            serializer = view.get_serializer(data=request.data, context=context)
            serializer.is_valid(raise_exception=True)
            view.perform_create(serializer)
            order = serializer.instance
            order_id = order.pk
            linked = CheckoutRequest.objects.filter(pk=record.pk, order__isnull=True).update(order_id=order_id)
            if linked != 1:
                raise RuntimeError('Checkout claim was not linked to the new order.')
    if request.query_params.get('confirmation') == 'uuid':
        if not fresh:
            order = record.order
        return Response({'id': str(order.public_id), 'code': order.code}, status=201 if fresh else 200)
    if request.query_params.get('confirmation') == 'id':
        return Response({'id': order_id}, status=201 if fresh else 200)
    if not fresh:
        order = record.order
    return Response(view.get_serializer(order).data, status=201 if fresh else 200)
