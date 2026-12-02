from rest_framework import serializers

from restaurants.models import City, RestaurantPartnerRequest

from .models import FAQ, ContactMessage, WaitlistSignup


class HoneypotMixin(serializers.Serializer):
    """Hidden field real visitors never fill in. Bots that do are silently ignored."""

    company_website = serializers.CharField(required=False, allow_blank=True, write_only=True)

    def is_spam(self) -> bool:
        return bool((self.initial_data or {}).get("company_website"))

    def validate(self, attrs):
        attrs.pop("company_website", None)
        return super().validate(attrs)


class ContactMessageSerializer(HoneypotMixin, serializers.ModelSerializer):
    name = serializers.CharField(max_length=120, trim_whitespace=True)
    message = serializers.CharField(min_length=10, max_length=5000, trim_whitespace=True)

    class Meta:
        model = ContactMessage
        fields = ("id", "name", "email", "topic", "message", "company_website", "created_at")
        read_only_fields = ("id", "created_at")


class WaitlistSignupSerializer(HoneypotMixin, serializers.ModelSerializer):
    city = serializers.CharField(required=False, allow_blank=True, max_length=100, write_only=True)

    class Meta:
        model = WaitlistSignup
        fields = ("id", "email", "city", "source", "company_website", "created_at")
        read_only_fields = ("id", "created_at")
        # Uniqueness is handled in create() so repeat sign-ups succeed idempotently.
        validators = []

    def validate_email(self, value):
        return value.strip().lower()

    def create(self, validated_data):
        raw_city = (validated_data.pop("city", "") or "").strip()
        city = None
        if raw_city:
            city = City.objects.filter(slug=raw_city).first() or City.objects.filter(name__iexact=raw_city).first()
        city_name = city.name if city else raw_city.replace("-", " ").title()
        obj, _ = WaitlistSignup.objects.get_or_create(
            email=validated_data["email"],
            city_name=city_name,
            defaults={
                "city": city,
                "source": validated_data.get("source", "")[:50],
                "ip_address": self.context.get("ip"),
            },
        )
        return obj


class WebPartnerRequestSerializer(HoneypotMixin, serializers.ModelSerializer):
    """Same record the app's 'Join as Partner' form creates, with friendlier input handling."""

    website = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=200)

    class Meta:
        model = RestaurantPartnerRequest
        fields = (
            "id", "restaurant_name", "contact_name", "email", "phone",
            "city_name", "website", "comments", "company_website", "status", "created_at",
        )
        read_only_fields = ("id", "status", "created_at")
        extra_kwargs = {"comments": {"required": False, "allow_null": True, "allow_blank": True}}

    def validate_phone(self, value):
        digits = "".join(ch for ch in value if ch.isdigit())
        if len(digits) < 7:
            raise serializers.ValidationError("Please enter a valid phone number.")
        return value.strip()

    def validate_website(self, value):
        value = (value or "").strip()
        if not value:
            return None
        if not value.lower().startswith(("http://", "https://")):
            value = "https://" + value
        serializers.URLField().run_validation(value)
        return value


class FAQSerializer(serializers.ModelSerializer):
    class Meta:
        model = FAQ
        fields = ("id", "audience", "question", "answer")
