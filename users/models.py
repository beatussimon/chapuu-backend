import uuid
from django.db import models
from django.contrib.auth.models import AbstractUser

class User(AbstractUser):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    class Role(models.TextChoices):
        CUSTOMER = 'CUSTOMER', 'Customer'
        SELLER = 'SELLER', 'Seller'
        ADMIN = 'ADMIN', 'Admin'
        SUPERUSER = 'SUPERUSER', 'Superuser'
        CHAPUUSTAFF = 'CHAPUUSTAFF', 'Chapuu Staff'
        CHEF = 'CHEF', 'Chef'
        DELIVERY = 'DELIVERY', 'Delivery Driver'
        ACCOUNTANT = 'ACCOUNTANT', 'Accountant'
    
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.CUSTOMER)
    # Business is an entitlement on the owner account, independent of platform roles.
    is_business = models.BooleanField(default=False, editable=False)
    branch_admin_for = models.ForeignKey(
        'stores.Store', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', editable=False,
    )
    phone_number = models.CharField(max_length=20, blank=True, null=True)
    loyalty_points = models.PositiveIntegerField(default=0)
    
    accepted_liability_policy = models.BooleanField(default=False)
    policy_accepted_at = models.DateTimeField(null=True, blank=True)
    profile_picture = models.ImageField(upload_to='profile_pictures/', null=True, blank=True)

    # Optional link to a specific store for staff roles (CHEF, DELIVERY)
    employed_store = models.ForeignKey('stores.Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='employees')

    # Saved/Favorited stores
    favorite_products = models.ManyToManyField('catalog.Product', related_name='favorited_by', blank=True)
    favorite_stores = models.ManyToManyField('stores.Store', related_name='favorited_by', blank=True)

    def save(self, *args, **kwargs):
        from django.utils import timezone
        if self.is_superuser or self.role == self.Role.SUPERUSER:
            self.role = self.Role.SUPERUSER
            self.is_superuser = True
            self.is_staff = True
        elif self.role in [self.Role.ADMIN, self.Role.CHAPUUSTAFF]:
            self.is_staff = True
            
        if self.accepted_liability_policy and not self.policy_accepted_at:
            self.policy_accepted_at = timezone.now()
            
        if self.profile_picture and not self.profile_picture._committed:
            from django.core.files.uploadedfile import UploadedFile
            if isinstance(self.profile_picture.file, UploadedFile):
                try:
                    from config.image_utils import compress_image
                    compressed = compress_image(self.profile_picture)
                    if compressed and compressed is not self.profile_picture:
                        self.profile_picture = compressed
                except Exception:
                    pass

        if self.branch_admin_for_id and (
            not self.is_active or self.employed_store_id != self.branch_admin_for_id
            or self.role not in (self.Role.ACCOUNTANT, self.Role.CHEF, self.Role.DELIVERY)
        ):
            self.branch_admin_for_id = None
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = set(kwargs['update_fields']) | {'branch_admin_for'}
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.username} ({self.role})"

class CustomerPreferences(models.Model):
    # Separate from User so profile, seller, staff and admin serializers cannot
    # include dietary data by selecting or serializing customer records.
    user = models.OneToOneField(User, on_delete=models.CASCADE, primary_key=True, related_name='+')
    foods = models.JSONField(default=list, blank=True)
    drinks = models.JSONField(default=list, blank=True)
    radius_km = models.PositiveSmallIntegerField(default=5)
    diet = models.CharField(max_length=10, default='any')
    allergies = models.JSONField(default=list, blank=True)
    other_allergy = models.CharField(max_length=60, blank=True)


class PushDevice(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='push_devices')
    push_token = models.CharField(max_length=255, unique=True)
    platform = models.CharField(max_length=20, blank=True, null=True) # e.g. 'ios', 'android'
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} - {self.platform} ({self.push_token[:10]}...)"


class SiteAppearance(models.Model):
    class Season(models.TextChoices):
        AUTO = 'auto', 'Automatic'
        NONE = 'none', 'None'
        CHRISTMAS = 'christmas', 'Christmas'
        NEW_YEAR = 'new_year', 'New Year'
        VALENTINE = 'valentine', "Valentine's Day"
        RAMADAN = 'ramadan', 'Ramadan'
        EID = 'eid', 'Eid'
        EASTER = 'easter', 'Easter'
        SPRING = 'spring', 'Spring'
        SUMMER = 'summer', 'Summer'
        AUTUMN = 'autumn', 'Autumn'
        WINTER = 'winter', 'Winter'

    season = models.CharField(max_length=16, choices=Season.choices, default=Season.AUTO)


class BusinessRequest(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    class Status(models.TextChoices):
        SIGN = 'SIGN', 'Awaiting seller'
        REVIEW = 'REVIEW', 'Awaiting approval'
        APPROVED = 'APPROVED', 'Approved'
        CANCELLED = 'CANCELLED', 'Cancelled'
        REVERSED = 'REVERSED', 'Returned to Seller'

    seller = models.ForeignKey(User, related_name='business_requests', on_delete=models.PROTECT)
    initiated_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name='+', null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=12, choices=Status.choices)
    agreement = models.TextField(blank=True)
    addendum = models.TextField(blank=True)
    agreed_at = models.DateTimeField(null=True)
    signature = models.TextField(blank=True)
    decided_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name='+', null=True)
    decided_at = models.DateTimeField(null=True)
    reversed_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name='+', null=True)
    reversed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['seller'], condition=models.Q(status__in=['SIGN', 'REVIEW']),
                                    name='one_pending_business_request'),
        ]


class BusinessDocument(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    # Keep these private, separate from the publicly served store media.
    request = models.ForeignKey(BusinessRequest, on_delete=models.CASCADE, related_name='documents')
    label = models.CharField(max_length=100)
    media_type = models.CharField(max_length=32)
    content = models.BinaryField()
