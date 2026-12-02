# Public Website API (`website` app)

Anonymous, read-mostly API used by the static Discount Buddy marketing website.
Base path: `/api/web/v1/`. No JWT — any `Authorization` header is ignored.

Restaurant/deal/review data is read live from the same tables the mobile apps
use (only `is_active=True`, `verified=True` restaurants in active cities; only
deals that are live right now and not exhausted). The app's own `/user/api/...`
and `/merchant/api/...` endpoints are unchanged.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET | `site` | Store links, contact emails, social links (blank ones omitted), founding-partner slots/remaining |
| GET | `home?city=<slug>` | Stats, 6 featured restaurants, cities, testimonials, loyalty spotlight, active spin wheel — one call for the home page |
| GET | `stats` | Live counters (restaurants, cities, active deals, redemptions, diners, reviews, average rating) |
| GET | `cities` | Active cities with `status` `live`/`coming_soon`, live restaurant count, cover image |
| GET | `cuisines?city=<slug>` | Active cuisines with live restaurant counts |
| GET | `restaurants` | Filters: `city`, `cuisine`, `q`, `deal_type`, `ending_soon=1`, `has_deals=1`, `open_now=1`, `featured=1`, `slugs=a,b`, `lat`,`lng`. Sort: `recommended`, `rating`, `newest`, `discount`, `distance` (needs lat/lng). `page`, `page_size` (≤48) |
| GET | `restaurants/<slug>` | Full profile: live deals, menu (structured or images), weekly hours, open status, gallery, facilities, loyalty, latest reviews + rating distribution, similar places. Logs a `RestaurantViewLog` (bots skipped) |
| GET | `restaurants/<slug>/reviews?page=&page_size=` | Paginated reviews |
| GET | `faqs[?audience=]` | Published FAQs grouped by `diners`/`partners`/`account` |
| GET | `testimonials` | Genuine 4–5★ in-app reviews with a comment |
| GET | `spin-wheel` | Slice labels of the active Spin to Win campaign (no odds or promo codes) |
| GET | `sitemap.xml` | Live XML sitemap of every restaurant, city and city×cuisine page on the website (cached 1 h, no throttle). Referenced from the website's `robots.txt` |
| POST | `contact` | `{name, email, topic, message}` → `ContactMessage`, emails the team |
| POST | `waitlist` | `{email, city?, source?}` → `WaitlistSignup` (idempotent per email+city) |
| POST | `partner-requests` | Same `RestaurantPartnerRequest` the app creates; accepts websites without `https://` |

Reviewer names are always "First L." — emails and surnames are never returned.
POST forms include a hidden `company_website` honeypot; filled-in submissions get a
fake 201 and are not stored.

## Admin

Django admin → **Website**: Site settings (singleton), FAQs, Contact messages,
Waitlist sign-ups. FAQs and site settings are seeded by migration `0002`.

## Configuration (env)

- `WEBSITE_ORIGINS` — comma-separated origins allowed by CORS. Defaults to the live website
  `https://discountbuddyapp.co.uk,https://www.discountbuddyapp.co.uk`. CORS applies only to
  `/api/web/` and the legacy `/user/api/restaurants/partner-requests`. With `DEBUG=True`,
  `localhost`/`127.0.0.1` on any port is allowed.
- `WEBSITE_BASE_URL` — public URL of the website used in sitemap links (default `https://discountbuddyapp.co.uk`).
- `PUBLIC_MEDIA_BASE_URL` — optional absolute prefix for media URLs.
- `WEB_READ_RATE` (default `240/min`), `WEB_FORM_RATE` (default `10/hour`) — per-IP throttles.
  Partner requests use the existing `partner_request` rate. Set `NUM_PROXIES` behind nginx.

GET responses are cached for 1–5 minutes (Django cache + `Cache-Control`).

## Deploy checklist

1. `pip install -r requirements.txt` (adds `django-cors-headers`)
2. `python manage.py migrate` (creates website tables and seeds FAQs/site settings)
3. Restart web workers (CORS already allows discountbuddyapp.co.uk + www; set `WEBSITE_ORIGINS` only to change it)
4. Review Site settings in admin (add social links; blank ones are hidden on the site)
