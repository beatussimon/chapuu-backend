from decimal import Decimal

from rest_framework import serializers


MAX_LINE_PRICE = Decimal('99999999.99')


class OptionChoiceSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=100)
    name = serializers.CharField(max_length=140)
    price_delta = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0)
    is_default = serializers.BooleanField(default=False)

    def to_internal_value(self, data):
        if isinstance(data, dict):
            for field in ('id', 'name'):
                if field in data and not isinstance(data[field], str):
                    raise serializers.ValidationError({field: 'Enter a string.'})
            if 'price_delta' in data and type(data['price_delta']) not in (int, float):
                raise serializers.ValidationError({'price_delta': 'Enter a numeric price.'})
            if 'is_default' in data and type(data['is_default']) is not bool:
                raise serializers.ValidationError({'is_default': 'Enter a boolean.'})
        return super().to_internal_value(data)

    def validate_price_delta(self, value):
        return float(value)


class OptionGroupSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=100)
    title = serializers.CharField(max_length=140)
    type = serializers.ChoiceField(choices=('single', 'multiple'))
    required = serializers.BooleanField()
    min_selection = serializers.IntegerField(min_value=0, required=False)
    max_selection = serializers.IntegerField(min_value=1, required=False)
    kind = serializers.ChoiceField(
        choices=('variation', 'preparation', 'seasoning', 'side', 'extra'), required=False,
    )
    choices = OptionChoiceSerializer(many=True, min_length=1, max_length=40)

    def to_internal_value(self, data):
        if isinstance(data, dict):
            for field in ('id', 'title'):
                if field in data and not isinstance(data[field], str):
                    raise serializers.ValidationError({field: 'Enter a string.'})
            if 'required' in data and type(data['required']) is not bool:
                raise serializers.ValidationError({'required': 'Enter a boolean.'})
            for field in ('min_selection', 'max_selection'):
                if field in data and type(data[field]) is not int:
                    raise serializers.ValidationError({field: 'Enter a whole number.'})
        return super().to_internal_value(data)

    def validate(self, data):
        choices = data['choices']
        if len({choice['id'] for choice in choices}) != len(choices):
            raise serializers.ValidationError({'choices': 'Choice IDs must be unique within each group.'})

        minimum, maximum = selection_limits(data)
        if not minimum <= maximum <= (1 if data['type'] == 'single' else len(choices)):
            raise serializers.ValidationError('Selection limits must fit the group type and number of choices.')
        if sum(choice['is_default'] for choice in choices) > maximum:
            raise serializers.ValidationError({'choices': 'Too many default choices for the selection limit.'})
        return data


def selection_limits(group):
    minimum = max(int(group['required']), group.get('min_selection', 0))
    maximum = group.get('max_selection', 1 if group['type'] == 'single' else len(group['choices']))
    return minimum, maximum


def validate_product_options(value):
    groups = OptionGroupSerializer(data=value, many=True, max_length=20)
    groups.is_valid(raise_exception=True)
    if len({group['id'] for group in groups.validated_data}) != len(groups.validated_data):
        raise serializers.ValidationError('Group IDs must be unique.')
    return groups.validated_data


def price_options(product, selections, *, base_price=None):
    groups = product.options
    if groups:
        try:
            groups = validate_product_options(groups)
        except serializers.ValidationError as error:
            raise serializers.ValidationError(
                f'The options for {product.name} have changed or are unavailable. Refresh the menu and try again.'
            ) from error

    if set(selections) - {group['id'] for group in groups}:
        raise serializers.ValidationError(f'The options for {product.name} have changed. Refresh the menu and try again.')

    selected_options = {}
    summary = []
    unit_price = product.price if base_price is None else base_price
    for group in groups:
        group_id = group['id']
        title = group['title']
        single = group['type'] == 'single'
        if group_id not in selections:
            selected = [choice['id'] for choice in group['choices'] if choice['is_default']]
        else:
            value = selections[group_id]
            if single and isinstance(value, str):
                selected = [value] if value else []
            elif not single and isinstance(value, list) and all(isinstance(choice, str) for choice in value):
                selected = value
            else:
                raise serializers.ValidationError(f'Invalid selection format for {title}.')
        minimum, maximum = selection_limits(group)
        if not minimum <= len(selected) <= maximum:
            if minimum == maximum:
                raise serializers.ValidationError(f'Select {minimum} option(s) from {title}.')
            raise serializers.ValidationError(f'Select between {minimum} and {maximum} option(s) from {title}.')
        if len(set(selected)) != len(selected):
            raise serializers.ValidationError(f'Select each choice from {title} only once.')
        choices = [choice for choice in group['choices'] if choice['id'] in selected]
        if len(choices) != len(selected):
            raise serializers.ValidationError(f'A choice for {title} is unavailable. Refresh the menu and try again.')
        if not choices:
            if group_id in selections:
                selected_options[group_id] = '' if single else []
            continue

        selected_options[group_id] = choices[0]['id'] if single else [choice['id'] for choice in choices]
        summary.append({
            'title': title,
            'choices': [{'name': choice['name'], 'price_delta': choice['price_delta']} for choice in choices],
        })
        unit_price += sum(Decimal(str(choice['price_delta'])) for choice in choices)

    if unit_price > MAX_LINE_PRICE:
        raise serializers.ValidationError(f'The selected options make the unit price for {product.name} too high.')
    return selected_options, summary, unit_price
