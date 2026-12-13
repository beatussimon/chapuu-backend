from rest_framework import serializers
from django.contrib.auth import get_user_model

User = get_user_model()

class UserSerializer(serializers.ModelSerializer):
    favorite_products = serializers.SerializerMethodField()
    business_request_status = serializers.CharField(read_only=True, allow_null=True)

    def get_favorite_products(self, obj):
        request = self.context.get('request')
        if not request or request.user != obj:
            return []
        return list(obj.favorite_products.values_list('pk', flat=True))

    billing_paused = serializers.SerializerMethodField()

    def get_billing_paused(self, obj):
        request = self.context.get('request')
        return bool(request and request.user.pk == obj.pk and obj.role == 'CUSTOMER'
                    and obj.stores.filter(billing_paused=True).exists())

    password = serializers.CharField(write_only=True, required=False)

    class Meta:
        model = User
        fields = ('id', 'public_id', 'billing_paused', 'is_active', 'username', 'password', 'role', 'phone_number', 'employed_store', 'loyalty_points',
                  'first_name', 'last_name', 'email', 'accepted_liability_policy', 'policy_accepted_at', 'profile_picture', 'favorite_stores', 'favorite_products', 'is_business', 'branch_admin_for', 'business_request_status')
        read_only_fields = ('loyalty_points', 'policy_accepted_at', 'favorite_stores', 'favorite_products', 'is_business', 'branch_admin_for')

    def validate(self, attrs):
        # Enforce required fields strictly on creation (Signup)
        if not self.instance:
            required_fields = {
                'first_name': "First name is required.",
                'last_name': "Last name is required.",
                'email': "Email address is required.",
                'phone_number': "Phone number is required.",
                'password': "Password is required.",
                'accepted_liability_policy': "You must accept the Terms & Conditions and Liability Policy to register."
            }
            errors = {}
            for field, message in required_fields.items():
                val = attrs.get(field)
                if val is None or val == '' or (field == 'accepted_liability_policy' and val is not True):
                    errors[field] = message
            
            if errors:
                raise serializers.ValidationError(errors)
        
        # Check for privilege escalation
        request = self.context.get('request')
        if request and request.user:
            current_user = request.user
            new_role = attrs.get('role')
            
            if self.instance:
                # Regular user self-update protection: block role and employed_store changes by non-admins
                if not (current_user.role in [User.Role.SUPERUSER, User.Role.ADMIN] or current_user.is_superuser):
                    if new_role and new_role != self.instance.role:
                        raise serializers.ValidationError({"role": "You cannot change your own role."})
                    new_store = attrs.get('employed_store')
                    if 'employed_store' in attrs and new_store != self.instance.employed_store:
                        raise serializers.ValidationError({"employed_store": "You cannot change your employed store."})

                if 'is_active' in attrs and (
                    current_user.pk == self.instance.pk or current_user.role not in ('ADMIN', 'SUPERUSER')
                ):
                    raise serializers.ValidationError({'is_active': 'Only another administrator can change account access.'})
                if new_role and current_user.pk == self.instance.pk and new_role != self.instance.role:
                    raise serializers.ValidationError({'role': 'Another platform owner must change your role.'})
                if new_role and new_role != self.instance.role:
                    if new_role not in ('CHEF', 'ACCOUNTANT', 'DELIVERY'):
                        attrs['employed_store'] = None
                    if new_role == 'SELLER' and self.instance.stores.filter(billing_paused=True).exists():
                        raise serializers.ValidationError({'role': 'Review overdue payments in Commissions first.'})
                # Update case:
                # If target is SUPERUSER or ADMIN, only SUPERUSER can edit them
                if (self.instance.role in [User.Role.SUPERUSER, User.Role.ADMIN] or self.instance.is_superuser) and not (current_user.role == User.Role.SUPERUSER or current_user.is_superuser):
                    raise serializers.ValidationError({"role": "Only the Platform Owner (Superuser) can modify Admin or Superuser accounts."})
                
                # If changing role to SUPERUSER or ADMIN, only SUPERUSER can do it
                if new_role and new_role != self.instance.role:
                    if new_role in [User.Role.SUPERUSER, User.Role.ADMIN] and not (current_user.role == User.Role.SUPERUSER or current_user.is_superuser):
                        raise serializers.ValidationError({"role": "Only the Platform Owner (Superuser) can promote accounts to Admin or Superuser."})
            else:
                # Create case:
                # If creating an ADMIN or SUPERUSER account, only SUPERUSER can do it
                if new_role in [User.Role.SUPERUSER, User.Role.ADMIN] and not (current_user.role == User.Role.SUPERUSER or current_user.is_superuser):
                    raise serializers.ValidationError({"role": "Only the Platform Owner (Superuser) can create Admin or Superuser accounts."})
                    
        return attrs

    def create(self, validated_data):
        password = validated_data.pop('password', None)
        user = User.objects.create(**validated_data)
        if password:
            user.set_password(password)
        user.save()
        return user

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        if 'role' in validated_data:
            instance.is_superuser = validated_data['role'] == User.Role.SUPERUSER
            instance.is_staff = validated_data['role'] in (User.Role.SUPERUSER, User.Role.ADMIN, User.Role.CHAPUUSTAFF)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.set_password(password)
        instance.save()
        return instance

class StaffSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8, trim_whitespace=False)
    store_name = serializers.CharField(source='employed_store.name', read_only=True)
    store_is_business = serializers.BooleanField(source='employed_store.owner.is_business', read_only=True)

    class Meta:
        model = User
        fields = ('id', 'public_id', 'username', 'password', 'first_name', 'last_name', 'email', 'role', 'phone_number', 'is_active', 'employed_store', 'store_name', 'store_is_business')
        read_only_fields = ('employed_store',)

    def validate_role(self, value):
        if value not in ['CHEF', 'ACCOUNTANT', 'DELIVERY']:
            raise serializers.ValidationError("Only staff roles (CHEF, ACCOUNTANT, DELIVERY) can be managed here.")
        return value

    def validate_password(self, value):
        if len(value.strip()) < 8:
            raise serializers.ValidationError("Use at least 8 characters.")
        return value

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        if password:
            instance.set_password(password)
        return super().update(instance, validated_data)
