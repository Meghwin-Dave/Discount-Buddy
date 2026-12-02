from django.urls import path

from . import views

app_name = "website"

urlpatterns = [
    path("site", views.SiteView.as_view(), name="site"),
    path("home", views.HomeView.as_view(), name="home"),
    path("stats", views.StatsView.as_view(), name="stats"),
    path("cities", views.CityListView.as_view(), name="cities"),
    path("cuisines", views.CuisineListView.as_view(), name="cuisines"),
    path("faqs", views.FAQListView.as_view(), name="faqs"),
    path("spin-wheel", views.SpinWheelView.as_view(), name="spin-wheel"),
    path("testimonials", views.TestimonialListView.as_view(), name="testimonials"),
    path("restaurants", views.RestaurantListView.as_view(), name="restaurants"),
    path("restaurants/<str:slug>", views.RestaurantDetailView.as_view(), name="restaurant-detail"),
    path("restaurants/<str:slug>/reviews", views.RestaurantReviewsView.as_view(), name="restaurant-reviews"),
    path("sitemap.xml", views.SitemapView.as_view(), name="sitemap"),
    path("contact", views.ContactView.as_view(), name="contact"),
    path("waitlist", views.WaitlistView.as_view(), name="waitlist"),
    path("partner-requests", views.PartnerRequestView.as_view(), name="partner-requests"),
]
