"""
Firebase Cloud Messaging (FCM) helper functions.

This module handles sending push notifications via Firebase.

Setup Instructions:
1. Install firebase-admin: pip install firebase-admin
2. Download your Firebase service account JSON file from Firebase Console
3. Add to settings.py:
   - FIREBASE_CREDENTIALS_PATH = BASE_DIR / "path/to/serviceAccountKey.json"
   OR
   - Set environment variable FIREBASE_CREDENTIALS with JSON content
"""
import logging
from typing import Dict, Any, Optional, Tuple

import logging
from typing import Dict, Any, Optional

logger = logging.getLogger(__name__)

# Firebase Admin SDK will be initialized lazily
_firebase_app = None


def _sanitize_data(data: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """
    Coerce a data payload to the string-only map FCM requires.

    None values are dropped rather than stringified, so clients never receive the
    literal "None" and can rely on key absence instead.
    """
    if not data:
        return None
    return {key: str(value) for key, value in data.items() if value is not None}


def initialize_firebase():
    """
    Initialize Firebase Admin SDK.
    This is called lazily when first FCM message is sent.
    Handles Django auto-reloader and 'already initialized' gracefully.
    """
    global _firebase_app
    
    if _firebase_app is not None:
        return _firebase_app
    
    try:
        import firebase_admin
        from firebase_admin import credentials
        from django.conf import settings
        import os
        
        # If an app is already initialized (e.g. after Django auto-reload),
        # just return it rather than calling initialize_app() again.
        try:
            _firebase_app = firebase_admin.get_app()
            logger.info("Firebase Admin SDK already initialized, reusing existing app")
            return _firebase_app
        except ValueError:
            pass  # No existing app – proceed to initialize

        # Try to get credentials from settings or environment
        cred = None
        
        # Option 1: Path to service account JSON file
        if hasattr(settings, 'FIREBASE_CREDENTIALS_PATH'):
            cred_path = settings.FIREBASE_CREDENTIALS_PATH
            if os.path.exists(cred_path):
                cred = credentials.Certificate(cred_path)
            else:
                logger.warning(f"Firebase credentials file not found at: {cred_path}")
        
        # Option 2: JSON content from environment variable
        if cred is None and os.environ.get('FIREBASE_CREDENTIALS'):
            import json
            cred_dict = json.loads(os.environ.get('FIREBASE_CREDENTIALS'))
            cred = credentials.Certificate(cred_dict)
        
        if cred is None:
            logger.warning(
                "Firebase credentials not configured. "
                "Set FIREBASE_CREDENTIALS_PATH in settings.py or "
                "FIREBASE_CREDENTIALS environment variable."
            )
            return None
        
        _firebase_app = firebase_admin.initialize_app(cred)
        logger.info("Firebase Admin SDK initialized successfully")
        print("✅ [FCM] Firebase Admin SDK initialized successfully with credentials")
        return _firebase_app
        
    except ImportError:
        logger.error(
            "firebase-admin package not installed. "
            "Install it with: pip install firebase-admin"
        )
        print("❌ [FCM] firebase-admin package NOT installed")
        return None
    except Exception as e:
        logger.error(f"Failed to initialize Firebase: {str(e)}")
        print(f"❌ [FCM] Failed to initialize Firebase: {str(e)}")
        return None


def is_stale_token_error(error) -> bool:
    """
    True when ``error`` means the FCM registration token can never work again
    (uninstalled / expired / issued by another Firebase project / malformed) and
    the DeviceToken row should be deactivated.

    INVALID_ARGUMENT is also raised for bad *payloads* (e.g. broken image URL),
    so it only counts when the message says the registration token is the problem.
    """
    if error is None:
        return False
    try:
        from firebase_admin import messaging
        if isinstance(error, (messaging.UnregisteredError, messaging.SenderIdMismatchError)):
            return True
    except ImportError:
        return False
    code = str(getattr(error, "code", "") or "").upper().replace("-", "_")
    if code in ("NOT_FOUND", "UNREGISTERED", "REGISTRATION_TOKEN_NOT_REGISTERED", "SENDER_ID_MISMATCH"):
        return True
    if code in ("INVALID_ARGUMENT", "INVALID_REGISTRATION_TOKEN"):
        return "registration token" in str(error).lower()
    return False


def send_fcm_message(
    token: str,
    title: str,
    body: str,
    data: Optional[Dict[str, Any]] = None,
    image_url: Optional[str] = None,
) -> Tuple[bool, Optional[Exception]]:
    """
    Send a push notification via Firebase Cloud Messaging.
    
    Args:
        token: FCM device token
        title: Notification title
        body: Notification body/message
        data: Optional data payload (must be string key-value pairs)
        image_url: Optional image URL for rich notification
    
    Returns:
        (sent, error): ``(True, None)`` on success, otherwise ``(False, exception)``
        (exception is None when Firebase is not configured).
    """
    try:
        # Initialize Firebase if not already done
        if initialize_firebase() is None:
            logger.warning("Firebase not initialized, skipping push notification")
            print("⚠️ [FCM] Firebase not initialized, skipping push notification")
            return False, None
        
        from firebase_admin import messaging
        
        data = _sanitize_data(data)
        
        # Build notification
        notification = messaging.Notification(
            title=title,
            body=body,
            image=image_url,
        )
        
        # Build message
        message = messaging.Message(
            notification=notification,
            data=data,
            token=token,
        )
        
        # Send message
        print(f"🚀 [FCM] Attempting to send message to token prefix: {token[:10]}...")
        response = messaging.send(message)
        logger.info(f"Successfully sent FCM message: {response}")
        print(f"✅ [FCM] Successfully sent FCM message. Response ID: {response}")
        return True, None
        
    except Exception as e:
        error_code = None
        # Handle specific Firebase errors
        try:
            from firebase_admin import _messaging_utils
            if hasattr(e, 'code'):
                error_code = e.code
            elif hasattr(e, 'cause') and hasattr(e.cause, 'code'):
                error_code = e.cause.code
        except ImportError:
            pass

        logger.error(f"Failed to send FCM message: {str(e)}")
        print(f"❌ [FCM] Failed to send FCM message: {str(e)} (Code: {error_code})")
        
        # Return False and the error code/exception to let caller decide what to do
        return False, e


def send_fcm_multicast(
    tokens: list,
    title: str,
    body: str,
    data: Optional[Dict[str, Any]] = None,
    image_url: Optional[str] = None,
) -> Dict[str, int]:
    """
    Send push notification to multiple devices at once.
    More efficient than sending individual messages.
    
    Args:
        tokens: List of FCM device tokens
        title: Notification title
        body: Notification body/message
        data: Optional data payload
        image_url: Optional image URL
    
    Returns:
        Dictionary with success_count and failure_count
    """
    try:
        if initialize_firebase() is None:
            logger.warning("Firebase not initialized, skipping multicast")
            return {"success_count": 0, "failure_count": len(tokens)}
        
        from firebase_admin import messaging
        
        data = _sanitize_data(data)
        
        # Build notification
        notification = messaging.Notification(
            title=title,
            body=body,
            image=image_url,
        )
        
        # Build multicast message
        message = messaging.MulticastMessage(
            notification=notification,
            data=data,
            tokens=tokens,
        )
        
        # Send multicast
        response = messaging.send_multicast(message)
        
        logger.info(
            f"Multicast sent: {response.success_count} success, "
            f"{response.failure_count} failures"
        )
        
        return {
            "success_count": response.success_count,
            "failure_count": response.failure_count,
        }
        
    except Exception as e:
        logger.error(f"Failed to send FCM multicast: {str(e)}")
        return {"success_count": 0, "failure_count": len(tokens)}


def send_fcm_batch(items: list) -> list:
    """
    Send many distinct messages in one go via messaging.send_each (max 500 per call).

    Each item is a dict with keys: token, title, body, data (optional), image_url (optional).
    Returns a list of (sent: bool, error) tuples aligned with ``items``.
    """
    if not items:
        return []
    if initialize_firebase() is None:
        logger.warning("Firebase not initialized, skipping batch push")
        return [(False, None)] * len(items)

    from firebase_admin import messaging

    results = []
    for start in range(0, len(items), 500):
        chunk = items[start : start + 500]
        messages = [
            messaging.Message(
                notification=messaging.Notification(
                    title=item["title"],
                    body=item["body"],
                    image=item.get("image_url"),
                ),
                data=_sanitize_data(item.get("data")),
                token=item["token"],
            )
            for item in chunk
        ]
        try:
            response = messaging.send_each(messages)
            results.extend(
                (r.success, None if r.success else r.exception) for r in response.responses
            )
        except Exception as e:
            logger.error(f"Failed to send FCM batch: {str(e)}")
            results.extend([(False, e)] * len(chunk))
    return results
