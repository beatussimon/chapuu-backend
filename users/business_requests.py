"""Review and sign Business agreements separately from new-store applications."""
import base64
import binascii
from io import BytesIO

from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from PIL import Image
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from orders.models import Order
from stores.branches import main_location
from stores.models import Notice
from .access import publish_access
from .models import BusinessDocument, BusinessRequest, User

Status = BusinessRequest.Status
OPEN = (Status.SIGN, Status.REVIEW)
TYPES = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp', 'application/pdf': 'pdf'}


def check(condition, message):
    if not condition:
        raise ValidationError({'detail': message})


def seller_agreement(seller):
    # Snapshot the seller agreement shown at onboarding, including any original trial.
    name = seller.get_full_name().strip() or '@' + seller.username
    store = seller.stores.order_by('pk').first()
    trading = f', trading as {store.name}' if store else ''
    text = (
        f'This agreement is entered into between Chapuu ("Platform") and {name} ("Seller"){trading}.'
        '\n\nLiability and Quality Compliance\n'
        'The Seller acknowledges that all liability for the preparation, food safety, hygienic handling, '
        'and legality of items sold rests exclusively with the Seller. The Platform operates solely as '
        'an ordering conduit and marketplace.'
    )
    original = seller.seller_applications.filter(status='APPROVED', created_store=store).first() if store else None
    if original and original.trial_period_days > 0:
        rate = '2%' if original.store_type == 'SHOP' else '7%'
        text += (f'\n\nFree Trial Period\nThe Seller is granted a {original.trial_period_days}-day free trial period '
                 f'from account activation. During this period, Platform commission is 0%. Standard commissions ({rate}) apply thereafter.')
    return text + ('\n\nElectronic Binding Signature\nBy signing below, you agree to all terms of this Agreement. '
                   'This digital signature is legally binding under the Electronic Transactions Act of Tanzania.')


def image_type(content, signature=False):
    try:
        with Image.open(BytesIO(content), formats=['PNG'] if signature else ['PNG', 'JPEG', 'WEBP']) as image:
            check(image.width * image.height <= (1_000_000 if signature else 20_000_000), 'Image dimensions are too large.')
            image.load()
            if signature:
                white = Image.new('RGBA', image.size, 'white')
                white.alpha_composite(image.convert('RGBA'))
                pixels = white.convert('L').histogram()
                check(sum(pixels[:160]) >= 30 and sum(pixels[200:]) >= 30, 'Draw your signature first.')
            return Image.MIME[image.format]
    except (OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError({'detail': 'Upload a readable image.'})


def documents(request):
    labels = [label.strip() for label in request.data.getlist('labels', [])] if hasattr(request.data, 'getlist') else []
    uploads = request.FILES.getlist('documents')
    check(1 <= len(labels) <= 6 and len(labels) == len(uploads), 'Name and upload each required document (1 to 6).')
    check(len(set(label.casefold() for label in labels)) == len(labels), 'Give each document a distinct name.')
    result = []
    for label, upload in zip(labels, uploads):
        check(0 < len(label) <= 100 and 0 < upload.size <= 5 * 1024 * 1024, 'Check the document name and 5 MB size limit.')
        content = upload.read()
        if content.startswith(b'%PDF-'):
            check(b'%%EOF' in content[-1024:], 'Upload a complete PDF.')
            media = 'application/pdf'
        else:
            media = image_type(content)
        result.append(BusinessDocument(label=label, media_type=media, content=content))
    return result


def active_request(seller):
    return seller.business_requests.filter(status__in=(*OPEN, Status.APPROVED)).order_by('-pk').first()


def live_orders(store_ids):
    return Order.objects.filter(store_id__in=store_ids).exclude(
        state__in=('COMPLETED', 'CANCELLED', 'EXPIRED', 'REFUNDED')
    )


def details(seller, admin=False):
    record = active_request(seller)
    data = {'business': seller.is_business, 'request': None}
    if record:
        data['request'] = {
            'id': record.id, 'public_id': str(record.public_id), 'status': record.status, 'agreement': record.agreement, 'addendum': record.addendum,
            'signature': record.signature, 'agreed_at': record.agreed_at, 'created_at': record.created_at,
            'documents': list(record.documents.order_by('id').values('id', 'public_id', 'label', 'media_type')),
        }
    if admin:
        main = main_location(seller)
        data['main_id'] = main.pk if main else None
        rows = list(seller.stores.order_by('pk').values('id', 'name', 'location', 'is_active', 'business_paused'))
        busy = set(live_orders([row['id'] for row in rows]).values_list('store_id', flat=True))
        data['stores'] = [dict(row, busy=row['id'] in busy) for row in rows]
        if not record and not seller.is_business:
            data['agreement'] = seller_agreement(seller)
    response = Response(data)
    response['Cache-Control'] = 'private, no-store'
    return response


def notify(actor, recipient, title, message):
    if recipient:
        Notice.objects.create(created_by=actor, target_user=recipient, title=title, message=message)


def require_current(record, data):
    check(record and str(record.pk) == str(data.get('request_id')), 'This request has changed. Reopen it to continue.')


def reverse(seller, record, actor, data):
    check(seller.is_business, 'This account is already a Seller.')
    check(data.get('confirmed') is True, 'Confirm the return to Seller.')
    check(data.get('request_id') == (record.pk if record else None), 'Reopen this account before confirming.')
    stores = list(seller.stores.select_for_update().order_by('pk'))
    main = main_location(seller)
    branches = [s for s in stores if s != main]
    if branches:
        check(main and main.is_active, 'An active main store is required.')
        check(data.get('main_id') == main.pk and data.get('branch_ids') == [s.pk for s in branches],
              'Review the current locations and confirm the branch pauses.')
        check(not live_orders([s.pk for s in branches]).exists(), 'Finish active branch orders before switching to Seller.')
        for branch in branches:
            branch.main_store = main
            if branch.is_active:
                branch.is_active = False
                branch.business_paused = True
            branch.save(update_fields=['main_store', 'is_active', 'business_paused'])
    for member in User.objects.select_for_update().filter(branch_admin_for__in=stores):
        member.branch_admin_for = None
        member.save(update_fields=['branch_admin_for'])
    # Existing Business accounts may predate signed requests.
    if not record:
        record = BusinessRequest(seller=seller, initiated_by=actor)
    record.status = Status.REVERSED
    record.reversed_by = actor
    record.reversed_at = timezone.now()
    record.save()
    seller.is_business = False
    seller.save(update_fields=['is_business'])
    notify(actor, seller, 'Account returned to Seller', 'Additional branches are paused until Business is restored. Branch admin access has ended.')


@transaction.atomic
def manage_request(request, pk):
    users = User.objects.select_for_update() if request.method == 'POST' else User.objects
    seller = get_object_or_404(users, pk=pk)
    check(seller.role == 'SELLER' and seller.is_active, 'Select an active seller.')
    if request.method == 'GET':
        return details(seller, admin=True)
    actor = request.user
    data = request.data
    action = data.get('action')
    record = active_request(seller)
    if action == 'reverse':
        reverse(seller, record, actor, data)
    elif action == 'invite':
        check(not seller.is_business and not record, 'This seller already has Business access or an open request.')
        addendum = data.get('addendum')
        check(isinstance(addendum, str), 'Provide the Business addendum.')
        addendum = addendum.strip()
        check(0 < len(addendum) <= 20000, 'Provide the Business addendum (up to 20,000 characters).')
        agreement = seller_agreement(seller)
        check(str(data.get('agreement')).replace('\r\n', '\n') == agreement, 'The agreement has changed. Reopen the request.')
        docs = documents(request)
        record = BusinessRequest.objects.create(
            seller=seller, initiated_by=actor, agreement=agreement, addendum=addendum, status=Status.SIGN,
        )
        for doc in docs:
            doc.request = record
        BusinessDocument.objects.bulk_create(docs)
        notify(actor, seller, 'Business agreement ready to sign', 'Review the documents and sign in your seller dashboard.')
        publish_access(seller.pk)
    elif action in ('approve', 'cancel'):
        require_current(record, data)
        check(not seller.is_business and record.status in OPEN, 'This request is already closed.')
        check(data.get('confirmed') is True, 'Confirm this decision first.')
        if action == 'approve':
            check(record.status == Status.REVIEW and record.signature and record.agreed_at and record.addendum
                  and record.agreement and record.documents.exists(), 'Documents, agreement and seller signature are required.')
            seller.is_business = True
            seller.save(update_fields=['is_business'])
            for store in seller.stores.select_for_update().filter(business_paused=True):
                store.is_active = True
                store.business_paused = False
                store.save(update_fields=['is_active', 'business_paused'])
            record.status = Status.APPROVED
            notify(actor, seller, 'Business upgrade approved', 'You can now add locations and manage branch admins.')
        else:
            record.status = Status.CANCELLED
            notify(actor, seller, 'Business request cancelled', 'Your account remains a Seller.')
            publish_access(seller.pk)
        record.decided_by = actor
        record.decided_at = timezone.now()
        record.save()
    else:
        raise ValidationError({'detail': 'Request a signed agreement before approving a Business upgrade.'})
    return details(seller, admin=True)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
@transaction.atomic
def seller_request(request):
    if request.user.role != 'SELLER' or not request.user.is_active:
        raise PermissionDenied()
    if request.method == 'GET':
        return details(request.user)
    seller = get_object_or_404(User.objects.select_for_update(), pk=request.user.pk, role='SELLER', is_active=True)
    record = active_request(seller)
    require_current(record, request.data)
    check(record.status == Status.SIGN and not seller.is_business, 'This request is no longer awaiting a signature.')
    check(request.data.get('agree') is True, 'Accept the seller agreement and Business addendum.')
    signature = request.data.get('signature')
    prefix = 'data:image/png;base64,'
    check(isinstance(signature, str) and signature.startswith(prefix) and len(signature) < 200000, 'Draw your signature.')
    try:
        image = base64.b64decode(signature[len(prefix):], validate=True)
    except binascii.Error:
        raise ValidationError({'detail': 'Draw your signature again.'})
    image_type(image, signature=True)
    record.status = Status.REVIEW
    record.agreed_at = timezone.now()
    record.signature = signature
    record.save(update_fields=['status', 'agreed_at', 'signature'])
    notify(seller, record.initiated_by, 'Signed Business agreement', f'Open Roles to review @{seller.username}.')
    publish_access(seller.pk)
    return details(seller)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def document(request, pk):
    user = request.user
    docs = BusinessDocument.objects.all()
    if not (user.is_superuser or user.role in ('ADMIN', 'SUPERUSER')):
        if user.role != 'SELLER':
            raise PermissionDenied()
        docs = docs.filter(request__seller=user)
    from config.references import reference
    doc = get_object_or_404(docs, **reference(pk))
    response = HttpResponse(bytes(doc.content), content_type=doc.media_type)
    response['Content-Disposition'] = f'attachment; filename="business-{doc.pk}.{TYPES[doc.media_type]}"'
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response
