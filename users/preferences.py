"""Account-only preferences. Order sharing is never inferred from these values."""
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import permissions, serializers
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import CustomerPreferences, User


class OwnCustomerPreferences(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return (
            user.is_authenticated and user.is_active and user.role == User.Role.CUSTOMER
            and not user.is_staff and not user.is_superuser
        )


class Selection(serializers.ListField):
    def __init__(self, *choices):
        # Reject unrecognized values without repeating the submitted text.
        child = serializers.ChoiceField(choices, error_messages={'invalid_choice': 'Unsupported choice.'})
        super().__init__(child=child, max_length=len(choices))

    def to_internal_value(self, data):
        if not isinstance(data, list) or len(data) > self.max_length:
            self.fail('invalid')
        values = super().to_internal_value(data)
        if len(values) != len(set(values)):
            raise serializers.ValidationError('Duplicate selection.')
        return values

    default_error_messages = {'invalid': 'Choose from the available options.'}


class PreferencesSerializer(serializers.Serializer):
    foods = serializers.ListField(child=serializers.UUIDField(), max_length=24)
    drinks = serializers.ListField(child=serializers.UUIDField(), max_length=24)

    def validate(self, attrs):
        from catalog.models import Product
        from catalog.dietary import beverage_categories
        products = Product.objects.filter(is_active=True, store__is_active=True, store__billing_paused=False)
        beverages = beverage_categories()
        for field, queryset, lookup in (
            ('foods', products.exclude(beverages), 'category__public_id'),
            ('drinks', products.filter(beverages), 'public_id'),
        ):
            keys = attrs[field]
            if keys:
                valid = set(queryset.filter(**{lookup + '__in': keys}).order_by().values_list(
                    lookup, flat=True).distinct())
                if len(valid) != len(keys):
                    raise serializers.ValidationError({field: 'Refresh nearby choices.'})
            attrs[field] = [str(key) for key in keys]
        return attrs

    radius_km = serializers.ChoiceField(choices=(2, 5, 10, 15), error_messages={'invalid_choice': 'Unsupported distance.'})
    diet = serializers.ChoiceField(choices=('any', 'vegetarian', 'vegan'), error_messages={'invalid_choice': 'Unsupported diet.'})
    allergies = Selection('peanuts', 'tree_nuts', 'milk', 'eggs', 'fish', 'shellfish', 'wheat', 'soy', 'sesame')
    other_allergy = serializers.CharField(allow_blank=True, max_length=60)

    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) - set(self.fields) - {'configured'}:
            raise serializers.ValidationError({'detail': 'Expected customer preferences only.'})
        if data.get('configured', True) is not True:
            raise serializers.ValidationError({'configured': 'Provide the complete preference form.'})
        if type(data.get('radius_km')) is not int:
            raise serializers.ValidationError({'radius_km': 'Choose a distance in kilometres.'})
        other = data.get('other_allergy')
        if not isinstance(other, str) or not other.isprintable() or '<' in other or '>' in other:
            raise serializers.ValidationError({'other_allergy': 'Enter a single line of plain text.'})
        return super().to_internal_value(data)


@method_decorator(never_cache, name='dispatch')
class CustomerPreferencesView(APIView):
    permission_classes = (OwnCustomerPreferences,)
    parser_classes = (JSONParser,)

    def get(self, request):
        entry = CustomerPreferences.objects.filter(user=request.user).first()
        if entry is None:
            return Response({'configured': False})
        return Response({'configured': True, **PreferencesSerializer(entry).data})

    def put(self, request):
        form = PreferencesSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        entry, _ = CustomerPreferences.objects.update_or_create(
            user=request.user, defaults=form.validated_data,
        )
        return Response({'configured': True, **PreferencesSerializer(entry).data})
