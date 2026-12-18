from django.core import signing
from django.shortcuts import render
from django.views import View
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt

from .models import EmailSuppression
from .services import read_unsubscribe_token
from .unsubscribe import resubscribe, unsubscribe

SCOPE_LABELS = {
    EmailSuppression.SCOPE_MARKETING: "DiscountBuddy deals and offers emails",
    EmailSuppression.SCOPE_OWNER_SERVICE: "restaurant reminder and weekly report emails",
    EmailSuppression.SCOPE_ALL: "all DiscountBuddy emails",
}


@method_decorator(csrf_exempt, name="dispatch")  # the signed token is the credential (RFC 8058 one-click)
class UnsubscribeView(View):
    """
    GET  -> confirm page with one button (no login).
    POST -> unsubscribe now. Also handles the mail client's one-click POST
            (body "List-Unsubscribe=One-Click"). POST action=resubscribe undoes it.
    """

    template_name = "emails/unsubscribe_page.html"

    def _ctx(self, token, email, scope, **extra):
        return {"token": token, "email": email, "scope": scope, "scope_label": SCOPE_LABELS.get(scope, ""), **extra}

    def get(self, request, token):
        try:
            email, scope = read_unsubscribe_token(token)
        except signing.BadSignature:
            return render(request, self.template_name, {"invalid": True}, status=400)
        return render(request, self.template_name, self._ctx(token, email, scope, step="confirm"))

    def post(self, request, token):
        try:
            email, scope = read_unsubscribe_token(token)
        except signing.BadSignature:
            return render(request, self.template_name, {"invalid": True}, status=400)
        if request.POST.get("action") == "resubscribe":
            resubscribe(email, scope)
            return render(request, self.template_name, self._ctx(token, email, scope, step="resubscribed"))
        unsubscribe(email, scope)
        return render(request, self.template_name, self._ctx(token, email, scope, step="done"))
