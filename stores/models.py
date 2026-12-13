import uuid
from django.db import transaction
from django.db import models
from django.core.validators import MaxValueValidator
from django.conf import settings
from config.image_utils import compress_image

class Store(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    handle = models.SlugField(max_length=48, editable=False, db_index=False, default='')

    class StoreType(models.TextChoices):
        RESTAURANT = 'RESTAURANT', 'Restaurant'
        SHOP = 'SHOP', 'Shop'

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='stores')
    name = models.CharField(max_length=255)
    store_type = models.CharField(max_length=20, choices=StoreType.choices, default=StoreType.RESTAURANT)
    location = models.TextField()
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True,
        help_text="Auto-set via Get Location button")
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True,
        help_text="Auto-set via Get Location button")
    directions = models.TextField(blank=True, null=True,
        help_text="Local landmark details or delivery directions provided by the seller")
    discount_percent = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(99)])
    discount_starts_at = models.DateTimeField(null=True, blank=True)
    discount_ends_at = models.DateTimeField(null=True, blank=True)
    discount_minimum = models.PositiveIntegerField(default=0, validators=[MaxValueValidator(99999999)])
    requires_table_for_dine_in = models.BooleanField(default=True,
        help_text="If True, table selection is mandatory for dine-in orders.")
    contact_phone = models.CharField(max_length=50, blank=True, null=True)
    contact_email = models.EmailField(blank=True, null=True)
    image = models.ImageField(upload_to='stores/', null=True, blank=True)
    is_active = models.BooleanField(default=True)
    billing_paused = models.BooleanField(default=False, editable=False)
    business_paused = models.BooleanField(default=False, editable=False)
    main_store = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='branches', editable=False)
    is_open = models.BooleanField(default=True, help_text="Store open/closed status toggle.")
    working_hours = models.CharField(max_length=255, default="08:00 AM - 10:00 PM", help_text="e.g. 08:00 AM - 10:00 PM")
    base_delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0.0)
    free_trial_start = models.DateTimeField(null=True, blank=True, help_text="Start date-time of promotional free trial")
    free_trial_end = models.DateTimeField(null=True, blank=True, help_text="End date-time of promotional free trial")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Auto-compress store image to WebP on upload
        if self.image and not self.image._committed:
            try:
                compressed = compress_image(self.image)
                if compressed and compressed is not self.image:
                    self.image = compressed
            except Exception:
                pass
        if not self._state.adding:
            return super().save(*args, **kwargs)
        from stores.handles import claim
        with transaction.atomic():
            super().save(*args, **kwargs)
            self.handle = claim(self)
            Store.objects.filter(pk=self.pk).update(handle=self.handle)


    def __str__(self):
        return f"{self.name} ({self.store_type})"

class StoreHandle(models.Model):
    handle = models.SlugField(max_length=48, primary_key=True)
    store = models.ForeignKey(Store, null=True, on_delete=models.SET_NULL, related_name='handles')


class GlobalPaymentMethod(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(max_length=100, unique=True, help_text="e.g. M-Pesa, Cash, Bank Transfer")
    logo = models.ImageField(upload_to='global_payment_methods/', null=True, blank=True, help_text="Official provider logo")
    requires_account_details = models.BooleanField(default=True, help_text="If True, sellers must provide Account Name and Number")
    is_active = models.BooleanField(default=True)

    def save(self, *args, **kwargs):
        if self.logo and hasattr(self.logo, 'file'):
            try:
                compressed = compress_image(self.logo)
                if compressed and compressed is not self.logo:
                    self.logo = compressed
            except Exception:
                pass
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

class StorePaymentMethod(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    @classmethod
    def transfer_methods(cls, store_id):
        from django.db.models.functions import Trim
        return cls.objects.filter(
            models.Q(global_payment_method__isnull=True) |
            models.Q(global_payment_method__is_active=True, global_payment_method__requires_account_details=True),
            store_id=store_id, is_active=True, account_number__isnull=False,
        ).alias(number=Trim("account_number")).exclude(number="").order_by("pk")

    @classmethod
    def payment_numbers(cls, store_id):
        numbers = []
        for method in cls.transfer_methods(store_id).select_related('global_payment_method'):
            template = method.global_payment_method
            row = dict(provider=template.name if template else method.provider,
                       account_name=method.account_name, account_number=method.account_number)
            if template and template.logo:
                row['logo_url'] = template.logo.url
            numbers.append(row)
        return numbers


    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='payment_methods')
    global_payment_method = models.ForeignKey(
        GlobalPaymentMethod,
        on_delete=models.PROTECT,
        related_name='store_methods',
        null=True,
        blank=True,
        help_text="Underlying global payment option template"
    )
    provider = models.CharField(max_length=100, help_text="e.g. M-Pesa, Bank Transfer, Cash")
    account_name = models.CharField(max_length=255, blank=True, null=True)
    account_number = models.CharField(max_length=100, blank=True, null=True)
    instructions = models.TextField(blank=True, null=True, help_text="e.g. Send to Till Number 123456")
    image = models.ImageField(upload_to='payment_methods/', null=True, blank=True, help_text="Network logo/image")
    is_active = models.BooleanField(default=True)

    def save(self, *args, **kwargs):
        if self.image and hasattr(self.image, 'file'):
            try:
                compressed = compress_image(self.image)
                if compressed and compressed is not self.image:
                    self.image = compressed
            except Exception:
                pass
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.provider} for {self.store.name}"

class KitchenSettings(models.Model):
    store = models.OneToOneField(Store, on_delete=models.CASCADE, related_name='kitchen_settings')
    max_concurrent_prep_slots = models.PositiveIntegerField(default=10)
    is_kitchen_paused = models.BooleanField(default=False)
    auto_approve_orders = models.BooleanField(default=True)
    default_prep_time_minutes = models.PositiveIntegerField(
        default=30,
        help_text="Fallback prep time in minutes if product estimated_prep_time_minutes is not set"
    )

    def __str__(self):
        return f"Kitchen Settings for {self.store.name}"

class Table(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='tables')
    number = models.CharField(max_length=10)
    capacity = models.PositiveIntegerField(default=2)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"Table {self.number} at {self.store.name}"

class Advertisement(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, null=True, blank=True, related_name='ads', help_text="Null means global admin ad.")
    title = models.CharField(max_length=255)
    media = models.FileField(upload_to='ads/', help_text="Image or Video for the TV dashboard")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Ad: {self.title} (Store: {self.store.name if self.store else 'GLOBAL'})"

class CurrencyConfig(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    """
    Stores available currencies and their exchange rates relative to
    the base currency (TZS). To add a new currency, just insert a row.
    """
    code = models.CharField(max_length=10, unique=True, help_text="e.g. TZS, USD, KES")
    name = models.CharField(max_length=50, help_text="e.g. Tanzanian Shilling")
    symbol = models.CharField(max_length=10, help_text="e.g. TSh, $, KSh")
    rate_to_base = models.DecimalField(
        max_digits=14, decimal_places=6, default=1.0,
        help_text="How many units of the base currency (TZS) equal 1 unit of this currency. TZS=1.0, USD≈2500."
    )
    is_default = models.BooleanField(default=False, help_text="The primary display currency.")
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Currency Configs"

    def __str__(self):
        return f"{self.code} ({self.symbol}) — rate {self.rate_to_base}"

    @classmethod
    def convert(cls, amount, from_code, to_code):
        """Read both conversion rates in one consistent database statement."""
        if from_code == to_code:
            return amount
        rates = dict(cls.objects.filter(code__in=[from_code, to_code]).values_list('code', 'rate_to_base'))
        if len(rates) != 2:
            raise cls.DoesNotExist('Currency unavailable.')
        from_rate, to_rate = rates[from_code], rates[to_code]
        # amount in base = amount * from_rate, then divide by to_rate
        base_amount = amount * from_rate
        return base_amount / to_rate

class Notice(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    title = models.CharField(max_length=255)
    message = models.TextField()
    store = models.ForeignKey(Store, on_delete=models.CASCADE, null=True, blank=True, related_name='notices', help_text="If null, it's a global notice.")
    target_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name='notices_received', help_text="If null, goes to all staff in the store/global.")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notices_sent')
    read_by = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='read_notices', blank=True)
    cleared_by = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='cleared_notices', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Notice: {self.title}"

class SystemSupportConfig(models.Model):
    support_phone = models.CharField(max_length=50, default="+255 700 000 000", help_text="Support telephone number (tel:)")
    support_email = models.EmailField(default="support@chapuu.co.tz", help_text="Support email address (mailto:)")
    support_sms = models.CharField(max_length=50, default="+255 700 000 000", help_text="Support SMS number (sms:)")
    support_whatsapp = models.CharField(max_length=100, default="255700000000", help_text="WhatsApp number (without '+' or leading zeros) or link")
    seller_support_phone = models.CharField(max_length=50, default="+255 700 000 111", help_text="Dedicated Seller Support Telephone")
    seller_support_email = models.EmailField(default="vendor-support@chapuu.co.tz", help_text="Dedicated Seller Support Email")
    seller_support_sms = models.CharField(max_length=50, default="+255 700 000 111", help_text="Dedicated Seller Support SMS")
    policy_warning = models.TextField(
        default="Violation of the system's policy (such as consecutive delivery locking or fraud) can get your store taken down permanently.",
        help_text="Policy warning shown to sellers for violations."
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "System Support Config"
        verbose_name_plural = "System Support Configs"

    def __str__(self):
        return f"System Support Config (Last updated: {self.updated_at})"

    @classmethod
    def get_solo(cls):
        obj, created = cls.objects.get_or_create(id=1)
        return obj

class StoreGalleryImage(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='gallery_images')
    image = models.ImageField(upload_to='store_galleries/')
    caption = models.CharField(max_length=255, blank=True, null=True, help_text="Short description of the photo")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Auto-compress store gallery image to WebP on upload
        if self.image and hasattr(self.image, 'file'):
            try:
                compressed = compress_image(self.image)
                if compressed and compressed is not self.image:
                    self.image = compressed
            except Exception:
                pass
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Gallery Image for {self.store.name} ({self.id})"


class SellerApplication(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    class Status(models.TextChoices):
        AWAITING_SIGNATURE = 'AWAITING_SIGNATURE', 'Awaiting Signature'
        PENDING_REVIEW = 'PENDING_REVIEW', 'Pending Review'
        UNDER_REVIEW = 'UNDER_REVIEW', 'Under Review'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    # Who is applying and who submitted it
    applicant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='seller_applications')
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='submitted_applications')

    # Proposed store details
    store_name = models.CharField(max_length=255)
    store_type = models.CharField(max_length=20, choices=Store.StoreType.choices, default=Store.StoreType.RESTAURANT)
    location = models.TextField()
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    directions = models.TextField(blank=True, default='')
    contact_phone = models.CharField(max_length=20, blank=True, default='')
    contact_email = models.EmailField(blank=True, default='')

    # Digital Signature data (captured from canvas as Base64 image)
    digital_signature = models.TextField(blank=True, default='')
    signed_at = models.DateTimeField(null=True, blank=True)

    # Review workflow
    status = models.CharField(max_length=25, choices=Status.choices, default=Status.AWAITING_SIGNATURE)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_applications')
    admin_notes = models.TextField(blank=True, default='')
    rejection_reason = models.TextField(blank=True, default='')
    trial_period_days = models.IntegerField(default=0, help_text="Number of free trial days (0 means no trial)")
    
    # Staff Evaluation Checklist
    estimated_customer_base = models.CharField(max_length=100, blank=True, default='')
    class ServiceQualityTier(models.TextChoices):
        LOW = 'LOW', 'Low'
        MID = 'MID', 'Mid'
        HIGH = 'HIGH', 'High'
        SUPER = 'SUPER', 'Super'
        PERFECT = 'PERFECT', 'Perfect'
    service_quality_rating = models.CharField(max_length=10, choices=ServiceQualityTier.choices, default=ServiceQualityTier.MID)
    staff_notes = models.TextField(blank=True, default='', help_text="Additional explanation and notes from staff.")

    # Link to created store (populated on approval)
    created_store = models.OneToOneField('Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='source_application')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Application #{self.id} — {self.store_name} by @{self.applicant.username} ({self.status})"


class ApplicationDocument(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    application = models.ForeignKey(SellerApplication, on_delete=models.CASCADE, related_name='venue_photos')
    image = models.ImageField(upload_to='applications/venue_photos/')
    caption = models.CharField(max_length=100, blank=True, default='')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Auto-compress to WebP
        if self.image and hasattr(self.image, 'file'):
            try:
                compressed = compress_image(self.image)
                if compressed and compressed is not self.image:
                    self.image = compressed
            except Exception:
                pass
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Photo for Application #{self.application_id}"


class StoreDeliveryDistanceRate(models.Model):
    """
    Stores actual historical and configured delivery fees set by the seller based on distance.
    Enables automatic self-improving delivery fee estimation without guessing or hardcoded fake numbers.
    """
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='delivery_distance_rates')
    distance_km = models.DecimalField(max_digits=5, decimal_places=1, help_text="Distance bracket in km (e.g. 1.0, 2.5, 5.0)")
    fee = models.DecimalField(max_digits=10, decimal_places=2, help_text="Delivery fee in TSh set by merchant")
    sample_orders_count = models.PositiveIntegerField(default=1, help_text="Number of completed orders at this distance bracket")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('store', 'distance_km')
        ordering = ['distance_km']

    def __str__(self):
        return f"{self.store.name} - {self.distance_km}km: TSh {self.fee}"


class TVSettings(models.Model):
    store = models.OneToOneField(Store, on_delete=models.CASCADE, related_name='tv_settings')
    mode = models.CharField(max_length=12, choices=[('hybrid', 'Hybrid'), ('orders', 'Order board'), ('menu', 'Digital menu')])
    seconds = models.PositiveSmallIntegerField(default=10)
    sound = models.BooleanField(default=True)
    show_ads = models.BooleanField(default=True)
    featured = models.JSONField(default=list, blank=True)
