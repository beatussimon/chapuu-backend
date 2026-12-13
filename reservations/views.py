from config.references import PublicLookupMixin, reference
from datetime import timedelta
from decimal import Decimal

from config.receipts import validate_receipt
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from config.pagination import StandardPagination
from stores.models import Store, Table, StorePaymentMethod
from .models import Reservation, TableSession, BookingPolicy
from .serializers import ReservationSerializer, TableSessionSerializer
from .services import ReservationEngine
from .lifecycle import expire, require, validate_time, notify, GRACE, HOLD


class Policy(serializers.ModelSerializer):
    deposit = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0.01'))

    class Meta:
        model = BookingPolicy
        fields = ['deposit', 'enabled']


class RequestDetails(serializers.Serializer):
    store = serializers.IntegerField(min_value=1)
    table = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    guest_count = serializers.IntegerField(min_value=1, max_value=500)
    duration_minutes = serializers.IntegerField(min_value=15, max_value=360, default=60)
    reservation_time = serializers.DateTimeField(required=False)
    deposit_amount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)


def managed(user):
    if user.role != 'SELLER':
        return Store.objects.none()
    return Store.objects.filter(owner=user, is_active=True, billing_paused=False)


def manager(user, store):
    if not managed(user).filter(pk=store.pk).exists():
        raise PermissionDenied()




class ReservationViewSet(PublicLookupMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = ReservationSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self):
        user = self.request.user
        qs = Reservation.objects.defer('proof').select_related('store__owner','table','customer','session','linked_order','settlement__order')
        if user.role == 'SELLER':
            qs = qs.filter(store__in=managed(user))
        elif user.role == 'CUSTOMER':
            qs = qs.filter(customer=user)
        else:
            return qs.none()
        store = self.request.query_params.get('store')
        if store:
            qs = qs.filter(store_id=serializers.IntegerField().run_validation(store))
        if self.action == 'list':
            expire(scope=qs)
        group = self.request.query_params.get('group')
        if group in ('Review','Upcoming','Seated'):
            state = {'Review':'PENDING','Upcoming':'CONFIRMED','Seated':'ACTIVE'}[group]
            return qs.filter(status=state).order_by('reservation_time','pk')
        if group == 'Decisions':
            qs = qs.filter(status__in=['CANCELLED','NO_SHOW'],outcome='').exclude(reference='')
        if group == 'History':
            qs = qs.filter(status__in=['CANCELLED','NO_SHOW','COMPLETED'])
        return qs.order_by('-created_at','-pk')

    @action(detail=False, methods=['get','put'])
    def policy(self, request):
        store = get_object_or_404(Store, **reference(request.query_params.get('store')), store_type='RESTAURANT', is_active=True, billing_paused=False)
        numbers = StorePaymentMethod.payment_numbers(store.pk)
        if request.user.role != 'CUSTOMER':
            manager(request.user, store)
        if request.method == 'PUT':
            manager(request.user, store)
            form = Policy(data=request.data)
            form.is_valid(raise_exception=True)
            require(numbers or not form.validated_data.get('enabled', True),
                    'Add a payment number under Payment Methods before enabling reservations.')
            BookingPolicy.objects.update_or_create(store=store, defaults=form.validated_data)
        policy = BookingPolicy.objects.filter(store=store).first()
        return Response(dict(id=store.pk, public_id=str(store.public_id), handle=store.handle, name=store.name, is_business=store.owner.is_business, hours=store.working_hours, payment_numbers=numbers,
                             tables=store.tables.filter(is_active=True).count(),
                             policy=Policy(policy).data if policy else None))

    @transaction.atomic
    def book(self, request, walk=False):
        form = RequestDetails(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        store = get_object_or_404(Store.objects.select_for_update(), pk=data['store'],
                                  is_active=True, billing_paused=False, store_type='RESTAURANT')
        if walk:
            manager(request.user,store)
        elif request.user.role != 'CUSTOMER':
            raise PermissionDenied('Only customers can book a table online.')
        expire(store)
        table = None
        if data.get('table'):
            table = get_object_or_404(Table, pk=data['table'], store=store, is_active=True,
                                      capacity__gte=data['guest_count'])
        args = dict(store=store, customer=request.user, guest_count=data['guest_count'],
                    duration_minutes=data['duration_minutes'], table=table)
        try:
            if walk:
                booking = ReservationEngine.create_walk_in(**args)
            else:
                policy = BookingPolicy.objects.select_for_update().filter(store=store,enabled=True).first()
                require(policy and data.get('deposit_amount') == policy.deposit,
                        'Booking terms changed. Reload the restaurant before paying.')
                numbers = StorePaymentMethod.payment_numbers(store.pk)
                require(numbers, 'This restaurant has no active payment number.')
                when = data.get('reservation_time')
                require(when and when > timezone.now()+HOLD,'Allow at least 15 minutes to pay.')
                validate_time(store, when, data['duration_minutes'])
                require(not Reservation.objects.filter(customer=request.user,store=store,status='PENDING',
                                                       reference='').exists(),
                        'Finish or cancel your unpaid hold in Orders first.')
                require(not Reservation.objects.filter(customer=request.user,store=store,
                    status__in=['CONFIRMED','PENDING'],reservation_time=when).exists(),
                    'You already have a reservation for this time.')
                booking = ReservationEngine.create_reservation(reservation_time=when, **args)
                booking.deposit_amount = policy.deposit
                booking.payment_instructions = '\n'.join(
                    ' · '.join(filter(None, (n['provider'], n['account_name'], n['account_number']))) for n in numbers
                )
                booking.save(update_fields=['deposit_amount','payment_instructions'])
        except ValueError as exc:
            raise ValidationError({'error':str(exc)})
        notify(booking)
        return Response(self.get_serializer(booking).data,status=201)

    def create(self, request, *args, **kwargs):
        return self.book(request)

    @action(detail=False,methods=['post'])
    def walk_in(self,request):
        return self.book(request,True)

    def locked(self,staff=False):
        obj = self.get_object()
        store = Store.objects.select_for_update().get(pk=obj.store_id)
        if staff or obj.customer_id != self.request.user.pk:
            manager(self.request.user,store)
        return Reservation.objects.select_for_update().get(pk=obj.pk)

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def pay(self,request,pk=None):
        b = self.locked()
        require(b.customer_id == request.user.pk and b.status == 'PENDING' and b.deposit_amount > 0
                and not b.reference and b.created_at+HOLD > timezone.now() and b.reservation_time > timezone.now(),
                'This hold is unavailable. Contact the restaurant if you already paid.')
        ref = serializers.CharField(max_length=120,min_length=3).run_validation(request.data.get('reference')).upper()
        require(not Reservation.objects.filter(store=b.store,reference=ref).exists(),'That payment reference was already used.')
        upload = serializers.ImageField().run_validation(request.FILES.get('receipt'))
        validate_receipt(upload)
        if upload.image.format not in ('JPEG', 'PNG', 'WEBP'):
            raise ValidationError({'error': 'Choose a JPEG, PNG or WebP receipt.'})
        # The browser already resized this. Preserve the reviewed bytes exactly.
        upload.seek(0)
        b.reference, b.proof = ref, upload.read()
        b.save(update_fields=['reference','proof'])
        notify(b, 'A deposit receipt is ready for review in Reservations and seating.', True)
        return Response(self.get_serializer(b).data)

    @action(detail=True)
    def receipt(self,request,pk=None):
        b = self.get_object()
        require(b.reference and b.proof,'No receipt submitted.')
        data = bytes(b.proof)
        # Existing deposits were stored as JPEG. New files may be lossless PNG.
        mime = 'image/png' if data.startswith(b'\x89PNG') else (
            'image/webp' if data.startswith(b'RIFF') else 'image/jpeg')
        return HttpResponse(data, content_type=mime, headers={
            'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def confirm(self,request,pk=None):
        b = self.locked(True)
        require(b.status=='PENDING' and b.deposit_amount>0 and b.reference and b.proof
                and b.reservation_time>timezone.now() and request.data.get('reference')==b.reference,
                'Cannot confirm without a valid deposit receipt before arrival.')
        self.check_slot(b,b.reservation_time)
        b.verified_at, b.verified_by, b.status = timezone.now(), request.user, 'CONFIRMED'
        b.save(update_fields=['status','verified_at','verified_by'])
        notify(b, 'Deposit verified. Your table is confirmed.')
        return Response(self.get_serializer(b).data)

    def check_slot(self,b,when):
        require(b.table and b.table.is_active and b.table.capacity>=b.guest_count and
                ReservationEngine.is_table_available(b.table,when,b.duration_minutes,b.pk),
                'This table is unavailable at that time.')

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def reschedule(self,request,pk=None):
        b = self.locked()
        require(self.get_serializer(b).get_can_modify(b) and not hasattr(b,'linked_order')
                and (b.reference or b.created_at+HOLD>timezone.now()), 'This booking cannot be moved.')
        when = serializers.DateTimeField().run_validation(request.data.get('reservation_time'))
        require(when >= timezone.now()+timedelta(hours=2),'Allow two hours before arrival.')
        validate_time(b.store,when,b.duration_minutes)
        self.check_slot(b,when)
        b.reservation_time=when
        b.save(update_fields=['reservation_time'])
        notify(b, 'The guest changed their arrival time.', True)
        return Response(self.get_serializer(b).data)

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def cancel(self,request,pk=None):
        b = self.locked()
        require(b.status in ('PENDING','CONFIRMED') and not hasattr(b,'session'), 'Booking already closed.')
        if b.customer_id==request.user.pk:
            require(self.get_serializer(b).get_can_modify(b),'Contact the restaurant within two hours of arrival.')
        if hasattr(b,'linked_order'):
            require(b.linked_order.state in ('CANCELLED','REFUNDED','EXPIRED'), 'Resolve the meal order first.')
        b.status='CANCELLED'
        b.save(update_fields=['status'])
        notify(b, 'Table cancelled. Check the deposit decision in your reservations.', request.user.pk == b.customer_id)
        return Response(self.get_serializer(b).data)

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def resolve(self,request,pk=None):
        b = self.locked(True)
        require(b.status in ('CANCELLED','NO_SHOW') and b.reference and not b.outcome,'No outstanding decision.')
        options = ['REFUNDED','RETAINED'] + ([] if b.verified_at else ['REJECTED'])
        b.outcome=serializers.ChoiceField(choices=options).run_validation(request.data.get('outcome'))
        b.outcome_note=serializers.CharField(max_length=500).run_validation(request.data.get('note'))
        b.resolved_by,b.resolved_at=request.user,timezone.now()
        b.save(update_fields=['outcome','outcome_note','resolved_by','resolved_at'])
        notify(b, f'Deposit {b.outcome.lower()}. {b.outcome_note}')
        return Response(self.get_serializer(b).data)

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def no_show(self,request,pk=None):
        b=self.locked(True)
        require(b.status=='CONFIRMED' and timezone.now()>=b.reservation_time+GRACE,'Cannot mark no-show until 30 minutes after arrival.')
        b.status='NO_SHOW'
        b.save(update_fields=['status'])
        notify(b)
        return Response({'status':b.status})

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def check_in(self,request,pk=None):
        b=self.locked(True)
        now=timezone.now()
        require(b.status=='CONFIRMED' and b.verified_at and b.reservation_time-HOLD <= now < b.reservation_time+GRACE,
                'Seat verified guests from 15 minutes early until 30 minutes after arrival.')
        if request.data.get('reassign') is True:
            require(not hasattr(b, 'linked_order'), 'Resolve the linked meal seating with the kitchen first.')
            choices = Table.objects.select_for_update().filter(
                store=b.store, is_active=True, capacity__gte=b.guest_count
            ).exclude(sessions__is_active=True).order_by('capacity', 'pk')
            alternative = next((t for t in choices if ReservationEngine.is_table_available(
                t, now, b.duration_minutes, b.pk)), None)
            require(alternative, 'No suitable table is free for the full visit.')
            b.table = alternative
            b.save(update_fields=['table'])
        self.check_slot(b,now)
        require(not TableSession.objects.filter(table=b.table,is_active=True).exists(),'Table is occupied.')
        session=ReservationEngine.activate_reservation(b)
        notify(b)
        return Response({'session_id':session.pk})


class TableSessionViewSet(PublicLookupMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class=TableSessionSerializer
    permission_classes=[permissions.IsAuthenticated]
    pagination_class=None

    def get_queryset(self):
        return TableSession.objects.filter(store__in=managed(self.request.user),is_active=True)

    @action(detail=True,methods=['post'])
    @transaction.atomic
    def close(self,request,pk=None):
        obj=self.get_object()
        session=get_object_or_404(TableSession.objects.select_for_update(),pk=obj.pk,is_active=True)
        b=get_object_or_404(Reservation.objects.select_for_update(),pk=session.reservation_id,status='ACTIVE')
        require(not b.verified_at, 'Use POS to apply the verified deposit and close this table.')
        b.status='COMPLETED'
        b.save(update_fields=['status','bill_total','outcome','resolved_by','resolved_at'])
        session.is_active,session.ended_at=False,timezone.now()
        session.save(update_fields=['is_active','ended_at'])
        notify(b, 'Your table is closed and your deposit was credited.' if b.verified_at else None)
        return Response(ReservationSerializer(b).data)

    @action(detail=True,methods=['post'])
    def settle(self,request,pk=None):
        from .settlement import settle
        from orders.serializers import OrderSerializer
        order = settle(self.get_object(), request)
        return Response(OrderSerializer(order, context={'request':request}).data, status=201)
