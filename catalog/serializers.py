from rest_framework import serializers
from catalog.models import Product, Category, InventoryStock, Ingredient, RecipeIngredient
from stores.models import Store
from catalog.options import validate_product_options
from catalog.thumbnails import product_thumbnail_url

class ProductSerializer(serializers.ModelSerializer):
    store_is_open = serializers.BooleanField(read_only=True)
    store_name = serializers.CharField(read_only=True)
    store_is_business = serializers.BooleanField(read_only=True)
    avg_rating = serializers.FloatField(read_only=True, allow_null=True)
    review_count = serializers.IntegerField(read_only=True, default=0)
    category_name = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()
    image2_url = serializers.SerializerMethodField()
    stock_quantity = serializers.SerializerMethodField()
    computed_is_available = serializers.SerializerMethodField()
    store_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = Product
        fields = [
            'id', 'public_id', 'slug', 'store', 'store_id', 'store_name', 'store_is_business', 'store_is_open', 'category', 'category_name', 'name', 'description',
            'price', 'volume_prices', 'discount_percent', 'discount_starts_at', 'discount_ends_at',
            'image', 'image_url', 'thumbnail_url', 'image2', 'image2_url', 'requires_inventory', 'requires_kitchen',
            'is_vegetarian', 'is_vegan',
            'estimated_prep_time_minutes', 'options', 'is_active', 'created_at',
            'stock_quantity', 'computed_is_available', 'avg_rating', 'review_count'
        ]

    def validate(self, attrs):
        from catalog.pricing import validate_discount_window, validate_tiers
        from rest_framework.exceptions import PermissionDenied
        request = self.context.get('request')
        store = attrs.get('store')
        if request and store and request.user.role == 'SELLER' and store.owner_id != request.user.pk:
            raise PermissionDenied('Manage products only in your own store.')
        if attrs.get('is_vegan'):
            attrs['is_vegetarian'] = True
        elif attrs.get('is_vegetarian') is False:
            attrs['is_vegan'] = False
        validate_discount_window(attrs, self.instance)
        if 'volume_prices' in attrs or 'price' in attrs:
            tiers = attrs.get('volume_prices', getattr(self.instance, 'volume_prices', []))
            price = attrs.get('price', getattr(self.instance, 'price', None))
            try:
                attrs['volume_prices'] = validate_tiers(tiers, Product.normalized_price(price))
            except serializers.ValidationError as error:
                raise serializers.ValidationError({'volume_prices': error.detail}) from error
        return attrs

    def validate_options(self, value):
        return validate_product_options(value)

    def get_category_name(self, obj):
        if obj.category:
            return obj.category.name
        return 'Uncategorized'

    def get_image_url(self, obj):
        if obj.image:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.image.url)
            return obj.image.url
        return None

    def get_thumbnail_url(self, obj):
        return product_thumbnail_url(obj)

    def get_image2_url(self, obj):
        if getattr(obj, 'image2', None):
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.image2.url)
            return obj.image2.url
        return None

    def get_stock_quantity(self, obj):
        if obj.requires_inventory:
            try:
                return obj.stock.quantity
            except Exception:
                return 0
        return None

    def get_computed_is_available(self, obj):
        if not obj.is_active:
            return False
        if obj.requires_inventory:
            try:
                return obj.stock.quantity > 0
            except Exception:
                return False
        return True

def category_image_url(category, request, *, include_children=False):
    image = category.rail_image
    if not image and hasattr(category, 'first_image'):
        name = category.first_image or (category.child_image if include_children else None)
        if not name:
            return None
        url = Product._meta.get_field('image').storage.url(name)
        return request.build_absolute_uri(url) if request else url
    if not image:
        products = Product.objects.filter(is_active=True, store__billing_paused=False).exclude(image='').exclude(image__isnull=True)
        product = products.filter(category=category).order_by('pk').first()
        if product is None and include_children:
            product = products.filter(category__parent=category).order_by('pk').first()
        image = product.image if product else None
    if not image:
        return None
    url = image.url
    return request.build_absolute_uri(url) if request else url


class SubcategorySerializer(serializers.ModelSerializer):
    product_count = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ['id', 'public_id', 'name', 'icon', 'parent', 'is_system', 'product_count', 'image_url']

    def get_product_count(self, obj):
        if hasattr(obj, 'direct_count'):
            return obj.direct_count
        return obj.products.filter(is_active=True, store__billing_paused=False).count()

    def get_image_url(self, obj):
        return category_image_url(obj, self.context.get('request'))


class CategorySerializer(serializers.ModelSerializer):
    product_count = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    subcategories = serializers.SerializerMethodField()
    store = serializers.PrimaryKeyRelatedField(queryset=Store.objects.all(), required=False, allow_null=True)

    class Meta:
        model = Category
        fields = ('id', 'public_id', 'store', 'name', 'parent', 'icon', 'is_system', 'product_count', 'image_url', 'subcategories')

    def get_subcategories(self, obj):
        if hasattr(obj, 'visible_children'):
            return SubcategorySerializer(obj.visible_children, many=True, context=self.context).data
        children = obj.subcategories.all().order_by('id')
        if children.exists():
            return SubcategorySerializer(children, many=True, context=self.context).data
        return []

    def get_product_count(self, obj):
        if hasattr(obj, 'visible_children'):
            return obj.direct_count + sum(child.direct_count for child in obj.visible_children)
        direct_count = obj.products.filter(is_active=True, store__billing_paused=False).count()
        subcat_count = Product.objects.filter(category__parent=obj, is_active=True).count()
        return direct_count + subcat_count

    def get_image_url(self, obj):
        return category_image_url(obj, self.context.get('request'), include_children=True)


class InventoryStockSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    ingredient_name = serializers.CharField(source='ingredient.name', read_only=True)

    class Meta:
        model = InventoryStock
        fields = ['id', 'public_id', 'product', 'product_name', 'ingredient', 'ingredient_name', 'quantity', 'low_stock_threshold']

class IngredientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ingredient
        fields = '__all__'

class RecipeIngredientSerializer(serializers.ModelSerializer):
    ingredient_name = serializers.CharField(source='ingredient.name', read_only=True)
    unit_of_measure = serializers.CharField(source='ingredient.unit_of_measure', read_only=True)
    
    class Meta:
        model = RecipeIngredient
        fields = ['id', 'public_id', 'product', 'ingredient', 'ingredient_name', 'unit_of_measure', 'quantity_required']
