import uuid
from django.db import models
from django.conf import settings
from stores.models import Store
from django.core.validators import MinValueValidator, MaxValueValidator

class StoreReview(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='reviews')
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviews')
    # Keep the original one-to-one link intact for historical store reviews.
    item_order = models.ForeignKey('orders.Order', on_delete=models.SET_NULL, null=True,
                                   blank=True, related_name='item_reviews')
    order = models.OneToOneField('orders.Order', on_delete=models.SET_NULL, null=True, blank=True, related_name='review')
    product = models.ForeignKey('catalog.Product', on_delete=models.CASCADE, null=True, blank=True, related_name='reviews')
    rating = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['item_order', 'product'], name='unique_order_product_review'),
        ]

    def __str__(self):
        target = f"{self.product.name} ({self.store.name})" if self.product else self.store.name
        return f"Review for {target} by {self.customer} - {self.rating} Stars"
