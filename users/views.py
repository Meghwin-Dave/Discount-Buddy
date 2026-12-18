import secrets
from datetime import timedelta

import threading
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.utils import timezone
from google.oauth2 import id_token
from google.auth.transport import requests as google_requests
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from drf_yasg.utils import swagger_auto_schema
import jwt
from jwt.algorithms import RSAAlgorithm

from .throttles import (
    AuthIPThrottle,
    OTPSendEmailThrottle,
    OTPVerifyEmailThrottle,
    UsernameCheckThrottle,
)

from .account_deletion import delete_account_with_otp, send_account_deletion_otp
from .apple_keys import get_apple_public_key
from .models import UserProfile, RegistrationOTP, PasswordResetOTP
from .otp import send_otp_email
from .serializers import (
    RegisterSerializer,
    UserSerializer,
    CustomTokenObtainPairSerializer,
    TokenLoginRequestSerializer,
    TokenRefreshRequestSerializer,
    SocialLoginRequestSerializer,
    RegisterInitSerializer,
    RegisterCompleteSerializer,
    VerifyOTPSerializer,
    UserUpdateSerializer,
    MarketingConsentSerializer,
    PasswordResetRequestSerializer,
    PasswordResetConfirmSerializer,
)

User = get_user_model()


class RegisterInitView(APIView):
    """
    Stage 1: accept email (and desired role) and send a 4-digit OTP.

    The email will later be used as the username as well.
    """

    throttle_classes = [AuthIPThrottle, OTPSendEmailThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = RegisterInitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]
        role = serializer.validated_data.get("role", UserProfile.ROLE_CUSTOMER)

        # Invalidate previous pending OTPs for this email.
        RegistrationOTP.objects.filter(email=email, is_verified=False).update(
            is_verified=True, verified_at=settings.TIME_ZONE and None
        )

        # Generate a 4-digit numeric OTP.
        otp_code = f"{secrets.randbelow(10000):04d}"
        expires_at = timezone.now() + timedelta(minutes=10)

        RegistrationOTP.objects.create(
            email=email,
            role=role,
            otp_code=otp_code,
            expires_at=expires_at,
        )

        from_email = settings.DEFAULT_FROM_EMAIL
        subject = "Your Discount Buddy verification code"
        message = f"Your verification code is {otp_code}. It expires in 10 minutes."

        # Send email asynchronously to improve response time (logged in EmailLog)
        send_otp_email(email, subject, message)

        return Response(
            {"detail": "Verification code sent to your email."},
            status=status.HTTP_200_OK,
        )


class ResendOTPView(APIView):
    """
    Resend OTP for registration if the first one wasn't received.
    Endpoint: POST /user/api/users/register/resend-otp
    """

    throttle_classes = [AuthIPThrottle, OTPSendEmailThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        email = request.data.get("email", "").strip()

        if not email:
            return Response(
                {"detail": "Email is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check if user already exists
        User = get_user_model()
        if User.objects.filter(email=email).exists():
            return Response(
                {"detail": "A user with this email already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Get the most recent OTP for this email (verified or not)
        otp_obj = (
            RegistrationOTP.objects.filter(email=email)
            .order_by("-created_at")
            .first()
        )

        # Check if OTP exists and is still valid (not expired)
        if otp_obj and not otp_obj.is_expired:
            # Calculate remaining time
            remaining_seconds = (otp_obj.expires_at - timezone.now()).total_seconds()
            remaining_minutes = int(remaining_seconds // 60)
            
            return Response(
                {
                    "detail": f"OTP already sent. Please wait {remaining_minutes} minutes before requesting a new one.",
                    "remaining_minutes": remaining_minutes,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Generate new OTP
        otp_code = f"{secrets.randbelow(10000):04d}"
        expires_at = timezone.now() + timedelta(minutes=10)

        # Create new OTP record
        RegistrationOTP.objects.create(
            email=email,
            role=otp_obj.role if otp_obj else UserProfile.ROLE_CUSTOMER,
            otp_code=otp_code,
            expires_at=expires_at,
        )

        from_email = settings.DEFAULT_FROM_EMAIL
        subject = "Your Discount Buddy verification code (Resent)"
        message = f"Your verification code is {otp_code}. It expires in 10 minutes."

        # Send email asynchronously (logged in EmailLog)
        send_otp_email(email, subject, message)

        return Response(
            {"detail": "New verification code sent to your email."},
            status=status.HTTP_200_OK,
        )


class VerifyOTPView(APIView):
    """
    Stage 2: verify OTP code.
    """

    throttle_classes = [AuthIPThrottle, OTPVerifyEmailThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = VerifyOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]
        otp = serializer.validated_data["otp"]

        try:
            otp_obj = (
                RegistrationOTP.objects.filter(email=email, is_verified=False)
                .order_by("-created_at")
                .first()
            )
        except RegistrationOTP.DoesNotExist:
            otp_obj = None

        if not otp_obj:
            return Response(
                {"detail": "No pending verification code for this email."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if otp_obj.is_expired:
            return Response(
                {"detail": "Verification code has expired."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if otp_obj.otp_code != otp:
            return Response(
                {"detail": "Invalid verification code."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Mark OTP as verified (but not yet consumed by registration)
        otp_obj.is_verified = True
        otp_obj.verified_at = timezone.now()
        otp_obj.save(update_fields=["is_verified", "verified_at", "updated_at"])

        return Response(
            {"detail": "OTP verified successfully."},
            status=status.HTTP_200_OK,
        )


class RegisterCompleteView(APIView):
    """
    Stage 3: create the user with a password.
    Requires that the OTP has already been verified (or verifies it again here).
    """

    throttle_classes = [AuthIPThrottle, OTPVerifyEmailThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = RegisterCompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]
        otp = serializer.validated_data["otp"]
        password = serializer.validated_data["password"]
        username = serializer.validated_data.get("username", "").strip()

        User = get_user_model()
        if User.objects.filter(email=email).exists():
            return Response(
                {"detail": "A user with this email already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Look for a verified OTP that matches
        otp_obj = (
            RegistrationOTP.objects.filter(email=email, is_verified=True, otp_code=otp)
            .order_by("-verified_at")
            .first()
        )

        if not otp_obj:
            # Fallback: check if it's currently unverified but valid (for backward compatibility if someone skips verify-otp step)
            otp_obj = (
                RegistrationOTP.objects.filter(email=email, is_verified=False, otp_code=otp)
                .order_by("-created_at")
                .first()
            )
            
            if not otp_obj:
                return Response(
                    {"detail": "Verification code is invalid or has not been verified."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            
            if otp_obj.is_expired:
                 return Response(
                    {"detail": "Verification code has expired."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            
            # If valid but not verified, mark it now
            otp_obj.is_verified = True
            otp_obj.verified_at = timezone.now()
            otp_obj.save(update_fields=["is_verified", "verified_at", "updated_at"])

        # Create the user
        role = otp_obj.role or UserProfile.ROLE_CUSTOMER
        
        # Use provided username or fall back to email prefix
        if not username:
            username = email.split("@")[0] or email
        
        register_serializer = RegisterSerializer(
            data={
                "email": email,
                "username": username,
                "password": password,
                "role": role,
            }
        )
        register_serializer.is_valid(raise_exception=True)
        user = register_serializer.save()

        # Apps that show the sign-up tick box always send marketing_opt_in (true or false):
        # that is the user's answer, so the one-time prompt is not shown later. Older app
        # versions never send it; those users get the in-app prompt instead.
        if role == UserProfile.ROLE_CUSTOMER and "marketing_opt_in" in request.data:
            from .consent import SOURCE_SIGNUP_CHECKBOX, set_marketing_consent

            set_marketing_consent(user, serializer.validated_data["marketing_opt_in"], SOURCE_SIGNUP_CHECKBOX)

        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class CheckUsernameAvailabilityView(APIView):
    """
    Check if a username is available before registration.
    Endpoint: GET /user/api/users/check-username?username=desired_username
    """

    throttle_classes = [UsernameCheckThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, *args, **kwargs):
        username = request.query_params.get("username", "").strip()

        if not username:
            return Response(
                {"available": False, "error": "Username is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Validate username format (alphanumeric, underscore, hyphen, 3-30 chars)
        import re
        if not re.match(r"^[a-zA-Z0-9_-]{3,30}$", username):
            return Response(
                {
                    "available": False,
                    "error": "Username must be 3-30 characters and contain only letters, numbers, underscores, or hyphens.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check if username exists
        if User.objects.filter(username=username).exists():
            return Response(
                {
                    "available": False,
                    "message": "Username is already taken.",
                },
                status=status.HTTP_200_OK,
            )

        # Username is available
        return Response(
            {
                "available": True,
                "message": "Username is available.",
                "username": username,
            },
            status=status.HTTP_200_OK,
        )


class RegisterView(generics.CreateAPIView):
    """
    Existing single-step registration (email + password) kept for backward compatibility.

    Prefer using the new two-stage `/users/register/init` and `/users/register/complete`
    endpoints for production flows.
    """

    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]
    authentication_classes = []


class MeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        serializer = UserSerializer(request.user)
        return Response(serializer.data)

    def patch(self, request, *args, **kwargs):
        serializer = UserUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(UserSerializer(request.user).data)


class MarketingConsentView(APIView):
    """
    Record the diner's marketing email choice.

    POST {"opt_in": true|false, "source": "in_app_prompt" | "settings_toggle" | "signup_checkbox"}
    """

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        from .consent import set_marketing_consent

        serializer = MarketingConsentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        set_marketing_consent(
            request.user,
            serializer.validated_data["opt_in"],
            serializer.validated_data["source"],
        )
        request.user.refresh_from_db()
        return Response(UserSerializer(request.user).data)


class LoginView(TokenObtainPairView):
    throttle_classes = [AuthIPThrottle]
    permission_classes = [permissions.AllowAny]
    serializer_class = CustomTokenObtainPairSerializer

    @swagger_auto_schema(
        tags=["Auth"],
        operation_summary="Obtain JWT (login)",
        operation_description="Returns `access` and `refresh` JWT tokens.",
        request_body=TokenLoginRequestSerializer,
        security=[],
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class RefreshTokenView(TokenRefreshView):
    permission_classes = [permissions.AllowAny]

    @swagger_auto_schema(
        tags=["Auth"],
        operation_summary="Refresh JWT access token",
        request_body=TokenRefreshRequestSerializer,
        security=[],
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class SocialLoginView(APIView):
    """
    Unified OAuth login view for Google and Apple.
    POST body: { "provider": "google"/"apple", "token": "..." }
    """
    permission_classes = [permissions.AllowAny]

    @swagger_auto_schema(
        tags=["Auth"],
        operation_summary="OAuth login (Google / Apple)",
        request_body=SocialLoginRequestSerializer,
        security=[],
    )
    def post(self, request, *args, **kwargs):
        provider = request.data.get("provider")
        token_str = (
            request.data.get("token")
            or request.data.get("id_token")
            or request.data.get("credential")
            or request.data.get("identityToken")
        )
        
        if not token_str:
            return Response(
                {"detail": "token, id_token, or credential is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Autodetect provider if not explicitly sent, for backward compatibility
        if not provider:
            if request.data.get("identityToken") or request.data.get("token") and not (request.data.get("id_token") or request.data.get("credential")):
                # This is a bit weak, but if token is passed and it's not and id_token/credential, 
                # we might assume apple if provider is missing. 
                # Better to require provider for the new endpoint.
                pass

        email = None
        
        if provider == "google" or not provider: # Default to google if provider missing for backward compatibility
            client_ids = getattr(settings, "GOOGLE_OAUTH_ALLOWED_CLIENT_IDS", [])
            if not client_ids:
                return Response(
                    {"detail": "Google OAuth is not configured."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )
            try:
                idinfo = id_token.verify_oauth2_token(
                    token_str,
                    google_requests.Request(),
                    client_ids,
                )
                email = idinfo.get("email")
            except Exception as e:
                if provider == "google":
                    return Response(
                        {"detail": f"Invalid Google token: {e!s}"},
                        status=status.HTTP_401_UNAUTHORIZED,
                    )
                # If provider was auto-detected, we might try apple next? 
                # No, let's keep it simple: required provider for new logic.
        
        if (provider == "apple") or (not email and not provider):
            allowed_client_ids = getattr(settings, "APPLE_OAUTH_ALLOWED_CLIENT_IDS", ["com.discountbuddy.iosapp"])
            try:
                token_header = jwt.get_unverified_header(token_str)
                apple_key = get_apple_public_key(token_header.get("kid"))
                if apple_key:
                    public_key = RSAAlgorithm.from_jwk(apple_key)
                    decoded_token = jwt.decode(
                        token_str,
                        public_key,
                        algorithms=["RS256"],
                        audience=allowed_client_ids,
                        issuer="https://appleid.apple.com",
                    )
                    email = decoded_token.get("email") or f"{decoded_token.get('sub')}@apple.com"
            except Exception as e:
                if provider == "apple":
                    return Response(
                        {"detail": f"Invalid Apple token: {e!s}"},
                        status=status.HTTP_401_UNAUTHORIZED,
                    )

        if not email:
            return Response(
                {"detail": "Authentication failed or unsupported provider."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        base_username = email.split("@")[0] or email
        username = base_username
        counter = 1
        
        while User.objects.filter(username=username).exists():
            username = f"{base_username}{counter}"
            counter += 1
        
        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                "username": username,
                "is_active": True,
            },
        )
        if created:
            user.set_unusable_password()
            user.save()
            UserProfile.objects.get_or_create(
                user=user,
                defaults={"role": UserProfile.ROLE_CUSTOMER},
            )
        
        refresh = RefreshToken.for_user(user)
        try:
            role = user.profile.role
        except UserProfile.DoesNotExist:
            role = None

        return Response(
            {
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": UserSerializer(user).data,
                "username": user.username,
                "role": role,
                "is_merchant": user.is_merchant,
                "is_customer": user.is_customer,
            },
            status=status.HTTP_200_OK,
        )


class DeleteAccountInitView(APIView):
    """
    Step 1: Send OTP for account deletion.
    """

    throttle_classes = [OTPSendEmailThrottle]
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        send_account_deletion_otp(request.user.email)
        return Response(
            {"detail": "Verification code sent to your email."},
            status=status.HTTP_200_OK,
        )


class DeleteAccountView(APIView):
    """
    Step 2: Verify OTP and delete account.
    """

    throttle_classes = [OTPVerifyEmailThrottle]
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request, *args, **kwargs):
        otp = request.data.get("otp")
        if not otp:
            return Response(
                {"detail": "OTP is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        success, error = delete_account_with_otp(request.user.email, otp)
        if not success:
            return Response(
                {"detail": error},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {"detail": "Account deleted successfully."},
            status=status.HTTP_204_NO_CONTENT,
        )

class LogoutView(APIView):
    """
    Logout view that blacklists the refresh token to end the session.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        try:
            refresh_token = request.data.get("refresh")
            if not refresh_token:
                return Response(
                    {"detail": "refresh token is required."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            
            # Stop pushes to this install once its owner logs out (also covers the
            # app's automatic logout path, where no separate deactivate call is made).
            device_id = request.data.get("device_id")
            if device_id:
                from notifications.models import DeviceToken
                DeviceToken.objects.filter(
                    user=request.user, device_id=device_id, is_active=True
                ).update(is_active=False)

            token = RefreshToken(refresh_token)
            token.blacklist()

            return Response(
                {"detail": "Successfully logged out."},
                status=status.HTTP_200_OK,
            )
        except Exception:
            return Response(
                {"detail": "Invalid refresh token or token already blacklisted."},
                status=status.HTTP_400_BAD_REQUEST,
            )


class PasswordResetRequestView(APIView):
    """
    Step 1: Accept email and send a 4-digit OTP for password reset.
    """

    throttle_classes = [AuthIPThrottle, OTPSendEmailThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]

        # Invalidate previous pending reset OTPs for this email.
        PasswordResetOTP.objects.filter(email=email, is_verified=False).update(
            is_verified=True, verified_at=timezone.now()
        )

        # Generate a 4-digit numeric OTP.
        otp_code = f"{secrets.randbelow(10000):04d}"
        expires_at = timezone.now() + timedelta(minutes=10)

        PasswordResetOTP.objects.create(
            email=email,
            otp_code=otp_code,
            expires_at=expires_at,
        )

        from_email = settings.DEFAULT_FROM_EMAIL
        subject = "Password Reset OTP - Discount Buddy"
        message = f"Your verification code for password reset is {otp_code}. It expires in 10 minutes. If you did not request this, please ignore this email."

        # Send email asynchronously to improve response time
        def send_otp_email():
            try:
                send_mail(subject, message, from_email, [email], fail_silently=False)
            except Exception:
                # Log the error if possible
                pass

        threading.Thread(target=send_otp_email).start()

        return Response(
            {"detail": "Reset code sent to your email."},
            status=status.HTTP_200_OK,
        )


class PasswordResetVerifyOTPView(APIView):
    """
    Optional Step 2: Verify the 4-digit OTP separately.
    """

    throttle_classes = [AuthIPThrottle, OTPVerifyEmailThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = VerifyOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]
        otp = serializer.validated_data["otp"]

        otp_obj = (
            PasswordResetOTP.objects.filter(email=email, is_verified=False, otp_code=otp)
            .order_by("-created_at")
            .first()
        )

        if not otp_obj:
            return Response(
                {"detail": "Invalid or expired verification code."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if otp_obj.is_expired:
            return Response(
                {"detail": "Verification code has expired."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Mark OTP as verified so confirm step knows it's valid
        otp_obj.is_verified = True
        otp_obj.verified_at = timezone.now()
        otp_obj.save(update_fields=["is_verified", "verified_at", "updated_at"])

        return Response(
            {"detail": "OTP verified successfully."},
            status=status.HTTP_200_OK,
        )


class PasswordResetConfirmView(APIView):
    """
    Step 3: Verify OTP and reset password.
    Supports both direct reset and following a verify-otp step.
    """

    throttle_classes = [AuthIPThrottle, OTPVerifyEmailThrottle]
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]
        otp = serializer.validated_data["otp"]
        password = serializer.validated_data["password"]

        # Check for a verified OTP first (from verify-otp step)
        otp_obj = (
            PasswordResetOTP.objects.filter(email=email, is_verified=True, otp_code=otp)
            .order_by("-verified_at")
            .first()
        )

        if not otp_obj:
            # Fallback: check if it's currently unverified but valid
            otp_obj = (
                PasswordResetOTP.objects.filter(email=email, is_verified=False, otp_code=otp)
                .order_by("-created_at")
                .first()
            )
            
            if not otp_obj:
                return Response(
                    {"detail": "Invalid or expired verification code."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if otp_obj.is_expired:
                return Response(
                    {"detail": "Verification code has expired."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Mark it as verified now
            otp_obj.is_verified = True
            otp_obj.verified_at = timezone.now()
            otp_obj.save(update_fields=["is_verified", "verified_at", "updated_at"])

        # Reset Password
        try:
            user = User.objects.get(email=email)
            user.set_password(password)
            user.save()
        except User.DoesNotExist:
            return Response(
                {"detail": "User not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            {"detail": "Password has been reset successfully."},
            status=status.HTTP_200_OK,
        )
