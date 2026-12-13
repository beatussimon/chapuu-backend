from zoneinfo import ZoneInfo

from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import SiteAppearance, User

Season = SiteAppearance.Season


def calendar_season(day):
    if day.month == 12:
        return Season.CHRISTMAS
    if day.month == 1 and day.day <= 7:
        return Season.NEW_YEAR
    if day.month == 2 and day.day == 14:
        return Season.VALENTINE
    return Season.NONE


class AppearanceInput(serializers.Serializer):
    season = serializers.ChoiceField(choices=Season.choices)


class AppearanceAccess(permissions.BasePermission):
    def has_permission(self, request, view):
        return request.method in permissions.SAFE_METHODS or (
            request.user.is_authenticated and (
                request.user.is_superuser or request.user.role in (User.Role.ADMIN, User.Role.SUPERUSER)
            )
        )


class AppearanceView(APIView):
    permission_classes = [AppearanceAccess]

    def get(self, request):
        selected = SiteAppearance.objects.filter(pk=1).values_list('season', flat=True).first() or Season.AUTO
        today = timezone.localdate(timezone=ZoneInfo('Africa/Dar_es_Salaam'))
        automatic = calendar_season(today)
        return Response({
            'season': selected,
            'active': automatic if selected == Season.AUTO else selected,
            'automatic': automatic,
            'options': dict(Season.choices),
        }, headers={'Cache-Control': 'no-store'})

    def put(self, request):
        serializer = AppearanceInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        SiteAppearance.objects.update_or_create(pk=1, defaults=serializer.validated_data)
        return self.get(request)
