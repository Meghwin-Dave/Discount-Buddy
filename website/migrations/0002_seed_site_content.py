"""Seed the website's editable content: site settings and launch FAQs.

Both are managed in Django admin afterwards (Website → Site settings / FAQs).
Re-running is safe: nothing is created if rows already exist.
"""
from django.db import migrations

FAQS = {
    "diners": [
        ("Is Discount Buddy free to use?", "Yes. Downloading the app, browsing restaurants and redeeming deals is free for diners. There's no subscription to sign up for."),
        ("How do I redeem a deal?", "Open the restaurant in the app, choose the deal you want and tap redeem. Show the redemption screen (or QR code) to the staff when you order or ask for the bill, and they'll validate it in seconds."),
        ("Can I use a deal multiple times?", "Each deal shows its own limits in the app, such as how many times you can use it, the dates it runs and any minimum spend, so always check the deal card before you order."),
        ("Do I need to book a table?", "Not always. Many deals are walk-in friendly, but you can request a reservation through the app and the restaurant will confirm or decline it. Booking is a good idea at busy times."),
        ("What if a restaurant refuses a deal?", "Please contact our support team straight away from the Help & Support section in the app or through our contact page. We take this seriously and will resolve it for you."),
        ("What are digital loyalty cards?", "Partner restaurants can offer digital stamp cards. Every visit, staff scan your in-app QR code to add a stamp. Once the card is full, you unlock the reward — like a free meal or coffee."),
        ("What is Spin to Win?", "Spin to Win is an in-app game run during special campaigns. Spin the wheel to win rewards such as discounts, free items or vouchers that are added to your account."),
        ("How do I delete my account?", "You can request account deletion from your profile in the app, or using our account deletion page. Your personal data will be removed in line with our privacy policy."),
    ],
    "partners": [
        ("How do I join as a restaurant partner?", "Fill in the partner form on our Become a Partner page (or in the app under 'Join as Partner'). Our partnership team will get in touch, help set up your profile and publish your first offer."),
        ("Who controls the offers?", "You do. Create percentage discounts, fixed-amount offers, combo deals, 2-for-1s, seasonal or limited-time campaigns — and pause or edit them whenever you like from the merchant dashboard."),
        ("Do I need any extra hardware?", "No. Deals and loyalty stamps are validated by scanning the customer's QR code with the Discount Buddy merchant app on any smartphone."),
        ("How do reservations work?", "Diners request a table through the app. You see the party size and preferred time on your dashboard and simply accept or decline — you're in control at every step."),
        ("What is the Founding Partner programme?", "Our first restaurant partners receive a complimentary professional reel (worth £200) — professional filming, editing and creative direction to showcase your restaurant."),
        ("Do you limit how many restaurants join per area?", "Yes. We intentionally limit onboarding within each area to help maintain visibility and exposure for our restaurant partners."),
        ("What insights will I get?", "Your dashboard shows restaurant views and clicks, booking activity, offer performance and redemptions, ratings and reviews, and how your activity changes over time."),
    ],
    "account": [
        ("Which devices are supported?", "Discount Buddy is available for iPhone on the App Store and for Android on Google Play."),
        ("Why does the app ask for my location?", "Location lets us show deals and restaurants near you and sort by distance. You can turn it off at any time in your phone settings and browse by city instead."),
        ("How do I update my profile?", "Go to the Profile tab and tap 'Edit profile' to update your name, photo and other details."),
        ("How do notifications work?", "We'll notify you about booking updates, rewards and new deals near you. You can manage notification preferences in the app or your device settings."),
    ],
}


def seed(apps, schema_editor):
    SiteSettings = apps.get_model("website", "SiteSettings")
    FAQ = apps.get_model("website", "FAQ")

    if not SiteSettings.objects.exists():
        SiteSettings.objects.create(
            pk=1,
            app_store_url="https://apps.apple.com/gb/app/discount-buddy-deals/id6760362068",
            play_store_url="https://play.google.com/store/apps/details?id=com.discountbuddy.app",
            contact_email="discountbuddy@markitupgroup.com",
            partner_email="info@markitupgroup.com",
            founding_partner_slots=50,
        )

    if not FAQ.objects.exists():
        FAQ.objects.bulk_create(
            FAQ(audience=audience, question=q, answer=a, order=i)
            for audience, items in FAQS.items()
            for i, (q, a) in enumerate(items)
        )


class Migration(migrations.Migration):
    dependencies = [("website", "0001_initial")]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
