"""
Merchant API for online agreement acceptance.

GET  /merchant/api/agreements/current?restaurant_id=   current version, key terms, checkbox text, status
POST /merchant/api/agreements/send-otp                  {restaurant_id, agreed}  -> code by email
POST /merchant/api/agreements/accept                    {restaurant_id, agreed, otp, version, document_sha256}
GET  /merchant/api/agreements/status                    acceptance status for each of my restaurants
GET  /merchant/api/agreements/read/<version>            public HTML page ("Read full agreement")
"""
from datetime import timedelta

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from users.otp import issue_email_otp, verify_email_otp
from users.permissions import IsRestaurant
from django.core.cache import cache
from rest_framework.throttling import UserRateThrottle

from users.models import RegistrationOTP
from users.throttles import OTPSendEmailThrottle, OTPVerifyEmailThrottle


class _AccountThrottle(UserRateThrottle):
    """Keyed on the logged-in account, so changing an `email` field in the body can't reset it."""

    cache_format = "throttle_agreement_%(scope)s_%(ident)s"


class AgreementOTPSendThrottle(_AccountThrottle):
    scope = "otp_send"


class AgreementOTPVerifyThrottle(_AccountThrottle):
    scope = "otp_verify"


MAX_WRONG_CODES = 5


def _wrong_code_key(user):
    return f"agreement-otp-wrong:{user.pk}"

from .models import AgreementAcceptance, AgreementVersion
from .rendering import blank_agreement_html, key_terms
from .services import CHECKBOX_TEXT, OTP_SCREEN_TEXT, THANKS_TEXT, create_online_acceptance, live_acceptance

UPDATE_BANNER_DAYS = 30


def _my_restaurant(request, restaurant_id):
    from restaurants.views import get_merchant_restaurants_queryset

    if not restaurant_id:
        raise serializers.ValidationError({"restaurant_id": "This field is required."})
    return get_object_or_404(get_merchant_restaurants_queryset(request.user), pk=restaurant_id)


def _current_version():
    version = AgreementVersion.current()
    if version is None:
        raise Http404("No partner agreement has been published yet.")
    return version


def _read_url(request, version):
    return request.build_absolute_uri(f"/merchant/api/agreements/read/{version.version}")


def acceptance_summary(acceptance, current):
    if acceptance is None:
        return {"status": "none", "needs_acceptance": True}
    needs_update = acceptance.version_id != current.id
    data = {
        "acceptance_id": str(acceptance.id),
        "status": acceptance.status,
        "status_label": acceptance.get_status_display(),
        "method": acceptance.method,
        "version": acceptance.version.version,
        "accepted_at": acceptance.accepted_at,
        "approved_at": acceptance.approved_at,
        "activation_date": acceptance.activation_date,
        "is_founding_partner": acceptance.is_founding_partner,
        "needs_acceptance": needs_update,
        "update_banner": None,
    }
    if needs_update and timezone.now() <= current.published_at + timedelta(days=UPDATE_BANNER_DAYS):
        effective = (current.published_at + timedelta(days=UPDATE_BANNER_DAYS)).date()
        data["update_banner"] = {
            "text": f"We're updating our Partner Agreement on {effective.day} {effective:%B %Y}.",
            "new_version": current.version,
        }
    return data


def version_payload(request, version):
    return {
        "version": version.version,
        "title": f"DiscountBuddy {version.title} (v{version.version})",
        "published_at": version.published_at,
        "document_sha256": version.sha256,
        "key_terms": key_terms(version),
        "read_url": _read_url(request, version),
        "checkbox_text": CHECKBOX_TEXT.format(version=version.version),
        "otp_screen_text": OTP_SCREEN_TEXT,
        "thanks_text": THANKS_TEXT,
        "otp_channel": "email",
    }


class CurrentAgreementView(APIView):
    permission_classes = [IsRestaurant]

    def get(self, request):
        version = _current_version()
        data = version_payload(request, version)
        restaurant_id = request.query_params.get("restaurant_id")
        if restaurant_id:
            restaurant = _my_restaurant(request, restaurant_id)
            data["restaurant"] = {
                "id": restaurant.id,
                "name": restaurant.name,
                **acceptance_summary(live_acceptance(restaurant), version),
            }
        return Response(data)


class AgreementStatusView(APIView):
    permission_classes = [IsRestaurant]

    def get(self, request):
        from restaurants.views import get_merchant_restaurants_queryset

        version = _current_version()
        rows = []
        for restaurant in get_merchant_restaurants_queryset(request.user).filter(is_active=True):
            rows.append(
                {"restaurant_id": restaurant.id, "restaurant_name": restaurant.name,
                 **acceptance_summary(live_acceptance(restaurant), version)}
            )
        return Response({"current_version": version.version, "restaurants": rows})


class SendOTPSerializer(serializers.Serializer):
    restaurant_id = serializers.IntegerField()
    agreed = serializers.BooleanField()

    def validate_agreed(self, value):
        if value is not True:
            raise serializers.ValidationError("Please tick the box to agree to the Partner Agreement.")
        return value


class SendAgreementOTPView(APIView):
    """Send the one-time code (reuses the registration OTP: same model, same email)."""

    permission_classes = [IsRestaurant]
    throttle_classes = [OTPSendEmailThrottle, AgreementOTPSendThrottle]

    def post(self, request):
        serializer = SendOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        restaurant = _my_restaurant(request, serializer.validated_data["restaurant_id"])
        version = _current_version()
        if not request.user.email:
            return Response({"detail": "Your account has no email address."}, status=status.HTTP_400_BAD_REQUEST)
        issue_email_otp(
            request.user.email,
            role="merchant",
            subject="Your DiscountBuddy code to accept the Partner Agreement",
            intro=f"You're accepting the DiscountBuddy Restaurant Partner Agreement (v{version.version}) "
            f"for {restaurant.name}.\n\n",
        )
        return Response(
            {"detail": "We've emailed you a code.", "otp_channel": "email", "sent_to": request.user.email,
             "otp_screen_text": OTP_SCREEN_TEXT}
        )


class AcceptSerializer(serializers.Serializer):
    restaurant_id = serializers.IntegerField()
    agreed = serializers.BooleanField()
    otp = serializers.CharField(max_length=10)
    version = serializers.CharField(max_length=10)
    document_sha256 = serializers.CharField(max_length=64)

    def validate_agreed(self, value):
        if value is not True:
            raise serializers.ValidationError("Please tick the box to agree to the Partner Agreement.")
        return value


class AcceptAgreementView(APIView):
    """Creates the AgreementAcceptance (status pending) only if box ticked AND OTP verified."""

    permission_classes = [IsRestaurant]
    throttle_classes = [OTPVerifyEmailThrottle, AgreementOTPVerifyThrottle]

    def post(self, request):
        serializer = AcceptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        restaurant = _my_restaurant(request, data["restaurant_id"])
        version = _current_version()

        if data["version"] != version.version or data["document_sha256"] != version.sha256:
            return Response(
                {"detail": "The agreement has been updated. Please read the latest version and accept again.",
                 "code": "version_changed"},
                status=status.HTTP_409_CONFLICT,
            )

        existing = live_acceptance(restaurant)
        if existing and existing.version_id == version.id:
            return Response(
                {"detail": "This agreement has already been accepted for this restaurant.",
                 "restaurant": acceptance_summary(existing, version)},
                status=status.HTTP_200_OK,
            )

        otp, error = verify_email_otp(request.user.email, data["otp"])
        if error:
            wrong = cache.get(_wrong_code_key(request.user), 0) + 1
            cache.set(_wrong_code_key(request.user), wrong, 60 * 30)
            if wrong >= MAX_WRONG_CODES:
                # Too many wrong guesses: kill the code; the merchant must request a new one.
                RegistrationOTP.objects.filter(email=request.user.email, is_verified=False).update(
                    expires_at=timezone.now()
                )
                cache.delete(_wrong_code_key(request.user))
                error = "Too many wrong codes. Please request a new code."
            return Response({"detail": error, "code": "otp_invalid"}, status=status.HTTP_400_BAD_REQUEST)
        cache.delete(_wrong_code_key(request.user))

        acceptance = create_online_acceptance(request=request, restaurant=restaurant, version=version, otp=otp)
        return Response(
            {"detail": THANKS_TEXT, "acceptance_id": str(acceptance.id),
             "restaurant": acceptance_summary(acceptance, version)},
            status=status.HTTP_201_CREATED,
        )


def read_agreement(request, version):
    """Public, printable HTML of an agreement version, as shown before acceptance."""
    obj = get_object_or_404(AgreementVersion, version=version)
    response = HttpResponse(blank_agreement_html(obj), content_type="text/html; charset=utf-8")
    response["X-Document-SHA256"] = obj.sha256
    response["Cache-Control"] = "public, max-age=300"
    return response
