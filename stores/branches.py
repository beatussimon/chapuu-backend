from rest_framework.exceptions import ValidationError


def main_location(owner):
    return owner.stores.filter(main_store__isnull=True).order_by('-is_active', 'pk').first()


def brand_name(name):
    if name.lower().endswith(' branch') and ' - ' in name:
        return name.rsplit(' - ', 1)[0]
    return name


def branch_title(main, label):
    brand = brand_name(main.name)
    label = label.strip()
    if label.lower().startswith(brand.lower() + ' - '):
        label = label[len(brand) + 3:]
    if label.lower().endswith(' branch'):
        label = label[:-7].strip()
    title = f'{brand} - {label} branch'
    if not label or label.casefold() == brand.casefold() or len(title) > 255:
        raise ValidationError({'name': 'Enter a short branch name, such as Masaki.'})
    return title


def location_fields(owner, label):
    main = main_location(owner)
    if not main or not owner.is_business:
        return {}
    name = branch_title(main, label)
    if owner.stores.filter(name__iexact=name).exists():
        raise ValidationError({'name': 'A branch with this name already exists.'})
    return {'name': name, 'main_store': main, 'store_type': main.store_type}
