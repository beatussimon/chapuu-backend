from rest_framework import serializers
from catalog.models import Product, Category, InventoryStock, Ingredient, RecipeIngredient
from stores.models import Store

class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    image2_url = serializers.SerializerMethodField()
    stock_quantity = serializers.SerializerMethodField()
    computed_is_available = serializers.SerializerMethodField()
    store_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = Product
        fields = [
            'id', 'store', 'store_id', 'category', 'category_name', 'name', 'description',
            'price', 'image', 'image_url', 'image2', 'image2_url', 'requires_inventory', 'requires_kitchen',
            'estimated_prep_time_minutes', 'options', 'is_active', 'created_at',
            'stock_quantity', 'computed_is_available'
        ]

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

class SubcategorySerializer(serializers.ModelSerializer):
    product_count = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ['id', 'name', 'icon', 'parent', 'is_system', 'product_count', 'image_url']

    def get_product_count(self, obj):
        return obj.products.filter(is_active=True).count()

    def get_image_url(self, obj):
        first_prod = obj.products.filter(is_active=True).exclude(image='').exclude(image__isnull=True).first()
        if first_prod and first_prod.image:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(first_prod.image.url)
            return first_prod.image.url
        return None

class CategorySerializer(serializers.ModelSerializer):
    product_count = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    subcategories = serializers.SerializerMethodField()
    store = serializers.PrimaryKeyRelatedField(queryset=Store.objects.all(), required=False, allow_null=True)

    class Meta:
        model = Category
        fields = '__all__'

    def get_subcategories(self, obj):
        children = obj.subcategories.all().order_by('id')
        if children.exists():
            return SubcategorySerializer(children, many=True, context=self.context).data
        return []

    def get_product_count(self, obj):
        direct_count = obj.products.filter(is_active=True).count()
        subcat_count = Product.objects.filter(category__parent=obj, is_active=True).count()
        return direct_count + subcat_count

    def get_image_url(self, obj):
        first_prod = obj.products.filter(is_active=True).exclude(image='').exclude(image__isnull=True).first()
        if first_prod and first_prod.image:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(first_prod.image.url)
            return first_prod.image.url
        subcat_prod = Product.objects.filter(category__parent=obj, is_active=True).exclude(image='').exclude(image__isnull=True).first()
        if subcat_prod and subcat_prod.image:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(subcat_prod.image.url)
            return subcat_prod.image.url
        return None

class InventoryStockSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    ingredient_name = serializers.CharField(source='ingredient.name', read_only=True)

    class Meta:
        model = InventoryStock
        fields = ['id', 'product', 'product_name', 'ingredient', 'ingredient_name', 'quantity', 'low_stock_threshold']

class IngredientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ingredient
        fields = '__all__'

class RecipeIngredientSerializer(serializers.ModelSerializer):
    ingredient_name = serializers.CharField(source='ingredient.name', read_only=True)
    unit_of_measure = serializers.CharField(source='ingredient.unit_of_measure', read_only=True)
    
    class Meta:
        model = RecipeIngredient
        fields = ['id', 'product', 'ingredient', 'ingredient_name', 'unit_of_measure', 'quantity_required']
