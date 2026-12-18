from django.urls import path

from . import views

urlpatterns = [
    path("current", views.CurrentAgreementView.as_view(), name="agreement-current"),
    path("status", views.AgreementStatusView.as_view(), name="agreement-status"),
    path("send-otp", views.SendAgreementOTPView.as_view(), name="agreement-send-otp"),
    path("accept", views.AcceptAgreementView.as_view(), name="agreement-accept"),
    path("read/<str:version>", views.read_agreement, name="agreement-read"),
]
