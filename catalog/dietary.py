from django.db.models import Q
from rest_framework import serializers


def beverage_categories():
    # Sellers use both top-level beverage categories and subcategories.
    drinks = Q()
    for word in ('drink', 'beverage', 'kinywaji', 'vinywaji', '饮料', '饮品'):
        drinks |= Q(category__name__icontains=word) | Q(category__parent__name__icontains=word)
    return drinks


class DietParameters(serializers.Serializer):
    diet = serializers.ChoiceField(choices=('vegan', 'vegetarian'), required=False)


def filter_diet(products, filters):
    # Only use explicit seller labels. Never infer suitability from product names.
    if filters.get('diet') == 'vegan':
        return products.filter(is_vegan=True)
    if filters.get('diet') == 'vegetarian':
        return products.filter(Q(is_vegetarian=True) | Q(is_vegan=True))
    return products
