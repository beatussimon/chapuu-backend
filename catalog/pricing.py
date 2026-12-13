"""All-unit quantity prices. Sum options after the tier, apply one promotion per order."""
from decimal import Decimal, ROUND_DOWN

from rest_framework import serializers


def validate_tiers(tiers, regular_price):
    if not isinstance(tiers, list) or len(tiers) > 12:
        raise serializers.ValidationError("Use a list of up to 12 volume prices.")
    previous_min, previous_price = 1, Decimal(str(regular_price))
    result = []
    for tier in tiers:
        if not isinstance(tier, dict) or set(tier) != {"min_quantity", "unit_price"}:
            raise serializers.ValidationError("Each tier needs a minimum quantity and a unit price.")
        minimum = tier["min_quantity"]
        if type(minimum) is not int or not previous_min < minimum <= 999999:
            raise serializers.ValidationError("Use increasing whole quantities from 2 to 999,999.")
        price = serializers.DecimalField(
            max_digits=10, decimal_places=2, min_value=Decimal("0.01")
        ).run_validation(tier["unit_price"])
        if price >= previous_price:
            raise serializers.ValidationError("Each unit price must be lower than the previous price.")
        result.append({"min_quantity": minimum, "unit_price": format(price, ".2f")})
        previous_min, previous_price = minimum, price
    return result


def volume_price(product, quantity):
    price = product.price
    for tier in product.volume_prices:
        if quantity < tier["min_quantity"]:
            break
        price = Decimal(str(tier["unit_price"]))
    return price


def online_discount(store, subtotal):
    """TZS is paid in whole shillings. Never round the discount above the offer."""
    if not store.discount_percent or subtotal < store.discount_minimum:
        return Decimal(0)
    return (subtotal * store.discount_percent / 100).quantize(Decimal("1"), rounding=ROUND_DOWN)
