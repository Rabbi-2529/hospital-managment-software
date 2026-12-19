# Hospital Management System — Full Project Plan (Multi-Tenant SaaS)

**Stack:** Python 3.12 · Django 5.x · PostgreSQL (prod) / SQLite (dev) · Bootstrap 5 · DataTables (server-side) · Select2 (AJAX) · FullCalendar · Chart.js · HTMX · Celery + Redis
**Repo:** `E:\hospital-managment-system`
**Shape:** Multi-tenant SaaS — many hospitals on one installation, each white-labelled (own name, logo, colours, domain)
**Date:** 2026-12-15

---

## 0. Decisions

| Decision | Choice | Reasoning |
|---|---|---|
| Tenancy model | **Shared schema, row-level isolation** — `Tenant` FK on every business model, scoped by a fail-closed manager | Same proven pattern as MediPOS. One DB, one migration run, cheap backups, easy cross-tenant platform reporting. Schema-per-tenant (`django-tenants`) means N× migration time and painful ops at 50+ hospitals. |
| Tenant = | One **hospital group** (the subscriber). Its **branches** are inside the tenant. | A chain with 3 hospitals is one paying customer with shared patients/staff. |
| Tenant resolution | `request.user.tenant` after login, **plus** subdomain / custom domain for the login + portal pages | `hospitalname.yourdomain.com` and optional `hms.hospital.com` |
| Isolation enforcement | `ContextVar` current-tenant + `TenantOwnedModel.objects` filtered, `all_objects` unfiltered, `bypass_tenant()` for platform admin only. Writes without a tenant **raise**. | Fails closed: a forgotten filter returns zero rows, never another hospital's rows |
| Admin UI | Custom dashboard (own templates, no Unfold) | Matches thingbd / MediPOS |
| DB | PostgreSQL in prod, SQLite in dev | Confirm if the server is MySQL-only |
| Auth | Custom `User` with `tenant` FK + `is_platform_staff` | — |
| i18n | English UI, `{% trans %}` from day 1, per-user + per-tenant default language | Bangla pack when you say |

**Two different "billing" exist — never conflate them:**
* `apps/subscriptions` — **the hospital pays you** (plans, trials, invoices, feature limits).
* `apps/billing` — **the patient pays the hospital** (OPD/IPD bills, insurance, receipts).

---

## 1. Tenancy architecture (the foundation everything sits on)

### 1.1 Core primitives (`apps/core`)

```python
# apps/core/tenancy.py  — current tenant lives in a ContextVar (per request/thread/Celery task)
get_current_tenant() / set_current_tenant() / tenant_context(tenant) / bypass_tenant()
class TenantMissingError(RuntimeError): ...

# apps/core/models.py
class TenantManager(models.Manager):
    """Scopes every query to the current tenant. No tenant -> no rows."""
    def get_queryset(self):
        qs = super().get_queryset()
        if is_tenant_bypassed():
            return qs
        tenant = get_current_tenant()
        if tenant is None:
            return qs.none()
        return qs.filter(tenant=tenant)

class TenantOwnedModel(TimeStampedModel):
    tenant = FK("tenants.Tenant", on_delete=CASCADE, editable=False, related_name="+")
    objects     = TenantManager()      # safe default
    all_objects = models.Manager()     # platform code only
    class Meta: abstract = True
    def save(self, *a, **kw):          # auto-stamp, and refuse to write tenant-less data
        if not self.tenant_id:
            tenant = get_current_tenant()
            if tenant is None:
                raise TenantMissingError(f"Cannot save {type(self).__name__} without an active tenant.")
            self.tenant = tenant
        super().save(*a, **kw)
```

**Every** business model in the project inherits `TenantOwnedModel`. Nothing hospital-specific is a plain `models.Model`.

### 1.2 Middleware order (`config/settings/base.py`)

```
SecurityMiddleware
SessionMiddleware
LocaleMiddleware
CommonMiddleware
CsrfViewMiddleware
AuthenticationMiddleware
apps.core.middleware.TenantMiddleware          # sets request.tenant from user.tenant
apps.audit.context.AuditMiddleware             # who did what
apps.core.middleware.UserLanguageMiddleware    # user lang -> tenant default
apps.subscriptions.middleware.SubscriptionGateMiddleware   # locks out lapsed hospitals
apps.masters.middleware.CurrentBranchMiddleware            # active branch in session
MessageMiddleware / XFrameOptionsMiddleware
```

### 1.3 Uniqueness, numbering and files under tenancy

* Every "unique" field becomes **unique per tenant**: `UniqueConstraint(fields=["tenant", "code"])`. MRN, invoice no, lab accession no, employee code — all scoped, so two hospitals can both have `MRN-2026-00001`.
* Document series (`OPD-{YY}{MM}-{####}`) configured **per tenant per branch**, generated inside a `select_for_update()` block so concurrent counters never collide.
* Media paths are tenant-partitioned: `media/t/<tenant_slug>/patients/…`, served through a permission-checking view (never a bare static URL) so one hospital can't guess another's report URLs.
* Celery tasks always take `tenant_id` and wrap work in `tenant_context(tenant)` — never rely on an ambient tenant.
* Management commands take `--tenant <slug>` or `--all-tenants`.

### 1.4 Safety net (built in Phase 0, enforced forever)

* `pytest` fixture creating **two** tenants; a parametrised test asserts every tenant-owned model returns 0 rows for the wrong tenant.
* A test that walks `apps.get_models()` and **fails the build** if a business model is not `TenantOwnedModel` (allow-list for genuinely global models).
* A check that no view uses `all_objects` outside `apps/platform/`.

---

## 2. Branding & theme engine — white-label, per tenant

Exactly what you asked for, now **per hospital**: each tenant sets its own name, logos and full colour palette; the platform has its own default used for the marketing site and the generic login page.

### 2.1 Models (`apps/branding`)

```python
class SiteIdentity(TenantOwnedModel):        # one row per tenant (platform default = tenant NULL row in a sibling table)
    site_name, site_short_name, tagline
    logo_light, logo_dark, logo_icon, favicon, login_bg, print_header
    legal_name, registration_no, bin_vat_no, license_no
    address, city, country, phone, hotline, email, website
    copyright_text, footer_note

class ThemePreset(models.Model):
    tenant     = FK(Tenant, null=True)       # NULL = built-in, shared with everyone
    name, is_builtin
    # brand
    primary, primary_hover, primary_subtle, secondary, accent
    # status
    success, info, warning, danger
    # surfaces
    body_bg, surface_bg, surface_alt_bg, border_color
    text_primary, text_muted, text_inverse
    # chrome
    sidebar_bg, sidebar_text, sidebar_active_bg, sidebar_active_text, sidebar_border
    topbar_bg, topbar_text
    # dark-mode overrides (blank = auto-derived)
    dark_body_bg, dark_surface_bg, dark_text_primary, dark_sidebar_bg, dark_border_color
    # shape & type
    border_radius (rem), font_family, font_size_base (rem)
    sidebar_width (px), density [comfortable|compact], shadow_strength [none|soft|medium|strong]

class ThemeSetting(TenantOwnedModel):
    active_preset, default_mode [light|dark|system], allow_user_override, rtl

class UserThemePreference(models.Model):
    user, preset (nullable), mode, density
```

### 2.2 How it reaches the page

1. `branding.context_processors.branding` → `site`, `theme` in every template, **cached per tenant** (`theme:<tenant_id>`), busted on save.
2. `_theme_vars.html` in `<head>` writes the tokens onto `:root`:

```html
<style id="theme-root">
:root{
  --bs-primary:{{ theme.primary }}; --primary-hover:{{ theme.primary_hover }};
  --primary-rgb:{{ theme.primary|hex_to_rgb }}; --primary-subtle:{{ theme.primary_subtle }};
  --surface-bg:{{ theme.surface_bg }}; --border-color:{{ theme.border_color }};
  --text-primary:{{ theme.text_primary }}; --text-muted:{{ theme.text_muted }};
  --sidebar-bg:{{ theme.sidebar_bg }}; --sidebar-active-bg:{{ theme.sidebar_active_bg }};
  --topbar-bg:{{ theme.topbar_bg }};
  --radius:{{ theme.border_radius }}rem; --font-sans:{{ theme.font_family }},system-ui;
  --fs-base:{{ theme.font_size_base }}rem; --sidebar-w:{{ theme.sidebar_width }}px;
}
[data-bs-theme="dark"]:root{ --body-bg:{{ theme.dark_body_bg }}; --surface-bg:{{ theme.dark_surface_bg }}; … }
</style>
```

3. **No literal hex anywhere in `static/css/`.** The DataTables skin, Select2 skin, FullCalendar skin, HTMX indicators, toasts and print stylesheets all read these variables only.
4. Chart.js reads the palette at runtime from `getComputedStyle(document.documentElement)`, so charts restyle on theme change and on the dark-mode toggle without a reload.
5. `python manage.py build_theme_css --tenant <slug>` can bake a cached `theme.css` per tenant if you later want to drop the inline `<style>`.

### 2.3 Screens

* **Settings → Branding** — name, tagline, logo uploads (light / dark / square icon / favicon / login background / letterhead) with live preview, legal + contact block used on every invoice, prescription and lab report.
* **Settings → Appearance** — colour pickers for all ~35 tokens grouped as Brand / Status / Surfaces / Sidebar / Topbar; radius, font, base size, sidebar width, density and shadow controls; **live preview pane** (sample card, table, buttons, badges, chart) updating instantly before save; reset-to-preset.
* **Preset library** — 10 built-ins (Clinical Teal, Medical Blue, Royal Indigo, Emerald Care, Slate Pro, Crimson, Sunset, Midnight, Mono Light, High Contrast), clone-to-edit as a tenant preset, import/export JSON.
* **Topbar** — light/dark/system toggle; per-user theme switcher when the hospital allows it.
* **Contrast guard** — on save, WCAG ratio checked for text-on-primary, text-on-sidebar, text-on-surface; warns under 4.5:1 and offers a corrected shade.

### 2.4 Logo rules

* `{% site_logo variant="light" %}` with a fallback chain: requested variant → light → icon → a text wordmark built from `site_short_name`, so a hospital that uploads nothing still looks finished.
* Pillow auto-resize to `@1x/@2x` (SVG passed through), favicon auto-generated at 16/32/180 px, size + mime validated, stored under the tenant's media prefix.
* One source feeds: login page, sidebar, collapsed rail, print letterheads, PDF reports, email templates, patient portal, and the browser tab.

---

## 3. Project layout

```
hospital-managment-system/
├─ config/                    # settings/{base,dev,prod,test}.py, urls, celery
├─ apps/
│  ├─ core/                   # tenancy.py, abstract models, DataTable base, Select2 endpoints, mixins
│  ├─ tenants/                # Tenant, domains, onboarding, provisioning
│  ├─ subscriptions/          # Plan, Subscription, SaaS invoices, feature flags, gate middleware
│  ├─ platform/               # super-admin console (the only place using all_objects / bypass_tenant)
│  ├─ branding/               # SiteIdentity, ThemePreset, ThemeSetting  (per tenant)
│  ├─ accounts/               # User, Role, StaffProfile, permissions
│  ├─ audit/                  # audit trail + middleware
│  ├─ masters/                # Branch, Department, Ward, Bed, Service, Tax, ICD, series
│  ├─ patients/   ├─ staff/   ├─ appointments/   ├─ emr/
│  ├─ laboratory/ ├─ radiology/ ├─ ipd/ ├─ ot/ ├─ emergency/
│  ├─ pharmacy/   ├─ inventory/ ├─ billing/      # patient billing + insurance/TPA
│  ├─ bloodbank/  ├─ ambulance/ ├─ hrm/
│  ├─ reports/    ├─ notifications/ ├─ portal/   ├─ website/   # public marketing + signup
│  └─ api/                    # DRF v1
├─ templates/  static/  media/  docs/  tests/  requirements/
```

---

## 4. Roles

**Platform side:** Platform Owner · Platform Support (impersonation, read-mostly) · Billing Admin.
**Tenant side:** Hospital Admin · Branch Manager · Doctor · Nurse · Receptionist · Lab Technician · Pathologist · Radiologist · Pharmacist · Accountant · Inventory Manager · HR · Blood Bank Officer · Ambulance Coordinator · Patient (portal).

Django perms + role groups + object scoping (a doctor sees only their own patients unless granted `view_all_patients`), branch scoping, module on/off per role, and a visual **permission matrix editor** (roles × modules × CRUD). Platform staff never appear in a tenant's user list.

---

## 5. Global UI standards

| Concern | Standard |
|---|---|
| **Tables** | DataTables **server-side** via one reusable `ServerSideDataTableView`: search, per-column filters, ordering, pagination, CSV/Excel/PDF/Print export, column visibility, saved state — and tenant scoping baked into the base queryset |
| **Dropdowns** | Select2 **AJAX** everywhere via a generic `/select2/<model>/` endpoint with permission + tenant checks, `minimumInputLength`, rich result templates (patient shows `MRN · Name · Age/Sex · Phone`), tag-style multi-select for diagnoses/allergies |
| **Calendars** | FullCalendar — appointments, OT schedule, duty roster, ambulance bookings; month/week/day/resource-timeline, drag-to-reschedule with a confirm modal |
| **Forms** | crispy-forms + Bootstrap 5, inline formsets for line items, client+server validation, autosave on long forms (EMR, discharge summary) |
| **Layout** | Collapsible searchable sidebar, breadcrumbs, sticky page header with primary action, right offcanvas quick-view, toasts, skeleton loaders, branch switcher in the topbar |
| **Print/PDF** | WeasyPrint on the tenant's letterhead: prescription, lab report, invoice/money receipt, discharge summary, admission slip, OT note, certificates, payslip |
| **Search** | ⌘K omnibox across patients, doctors, invoices, admissions — tenant-scoped |
| **A11y** | Keyboard navigable, focus rings from theme tokens, ARIA labels, contrast-checked palettes |

---

## 6. Phase-by-phase build

Each phase ends with: migrations applied, seed/demo data, **cross-tenant isolation tests green**, screens reachable from the sidebar, a note in `docs/CHANGELOG.md`. One stacked branch per phase (`phase-1-tenancy`, `phase-2-accounts`, …).

### Phase 0 — Foundation & tenancy core
Scaffold, split settings, `.env` (django-environ), requirements, `TimeStampedModel` / `SoftDeleteModel`, **`core/tenancy.py` + `TenantManager` + `TenantOwnedModel`**, logging, error pages, pre-commit (black, ruff, isort), the two-tenant test fixture and the "every business model is tenant-owned" build check.
**Done when:** `runserver` boots, `/healthz` is 200, and the isolation test harness runs.

### Phase 1 — Tenants, plans & the subscription gate
`Tenant` (name, slug, status, trial_ends_at, paid_until, suspended_reason) with `AccessState` (trial / active / grace / expired / suspended) computed identically in Python and in the queryset; `TenantDomain` (subdomain + custom domain); `Plan` (price, period, module flags, limits: branches, users, beds, patients, storage); `Subscription` + SaaS invoices + payment record; `SubscriptionGateMiddleware` (read-only or lock-out screen past grace); feature-flag helper `tenant.can("pharmacy")`; usage counters; expiry-reminder Celery job; `provision_tenant` service (creates tenant, admin user, default branding, default masters).
**Done when:** a tenant on an expired trial sees the renewal screen; one on a Basic plan has the OT module hidden.

### Phase 2 — Accounts, roles & dashboard shell
Custom `User` (+`tenant`, `is_platform_staff`), login/logout/password reset, optional TOTP 2FA, staff profile, roles & permission matrix, session security, login activity log, the dashboard layout (sidebar/topbar/breadcrumbs/toasts/branch switcher), **the reusable DataTables base view, the generic Select2 endpoints, the FullCalendar base and the Chart.js theme bridge**, ⌘K search shell.
**Done when:** two roles in two tenants log in and see different menus and strictly separated data.

### Phase 3 — Branding & theme engine (white-label)
Everything in §2: models, cached context processor, token CSS, 10 presets, branding screen, appearance editor with live preview, logo/favicon pipeline, dark mode, per-user override, contrast guard, `build_theme_css`, tenant-partitioned media.
**Done when:** Hospital A is teal with its own logo and Hospital B is indigo with its own, on the same server, and changing a colour restyles tables, Select2, calendar, charts **and printed PDFs** with no code change.

### Phase 4 — Platform admin console (`apps/platform`)
Tenant list with state badges, create/suspend/reactivate, plan changes, SaaS invoicing & payments, usage dashboard (patients/users/storage per tenant), MRR & churn charts, **secure impersonation** ("view as" with a persistent banner + audit entry), platform-wide announcements/maintenance banner, support ticket inbox, feature-flag overrides. The only module permitted to call `bypass_tenant()`.

### Phase 5 — Public website, signup & onboarding
Marketing pages (features, pricing from `Plan`, contact), self-serve **signup → tenant provisioning → onboarding wizard** (hospital details, logo, colours, branches, departments, first users, sample data toggle), email verification, subdomain claim + availability check, demo-request form.
**Done when:** a stranger signs up and lands in a fully branded, usable hospital in under 3 minutes.

### Phase 6 — Master data
Branch, Department, Designation, Floor/Block, Ward, Room, Bed (+ types & tariffs), Service catalogue & price list (per branch), Tax/VAT, Discount reasons, Payment methods, Units, ICD-10 import, Medicine categories, Document series, Holidays, Shifts. All with DataTables lists, Select2 feeds, Excel bulk import.

### Phase 7 — Patients
Registration with auto MRN (per tenant), demographics, webcam photo, NID/passport, blood group, allergies, chronic conditions, next of kin, insurance details, document vault, duplicate detection & merge, **360° patient timeline** (visits, admissions, labs, prescriptions, bills), barcode/QR patient card.

### Phase 8 — Doctors & staff
Doctor profile (specialities, qualifications, registration no, consultation/follow-up/emergency fees, commission rules), weekly availability slots, leave/unavailability, duty roster on FullCalendar, nurse & technician profiles, public profile for the portal.

### Phase 9 — Appointments & OPD queue
Counter + online booking, slot engine (no double-booking, buffer, cap per slot), FullCalendar resource view by doctor/department, drag-to-reschedule, cancel/no-show, waiting list, **token/queue display board** for the waiting hall, check-in → queue → called → in-consultation, SMS/email reminders, recurring follow-ups.

### Phase 10 — Consultation / EMR
Visit, vitals (BP, pulse, temp, SpO₂, weight, height, BMI with trend charts), chief complaint, history, examination, provisional & final diagnosis (ICD-10 via Select2 tags), **prescription builder** (medicine Select2 with dose/frequency/duration/route/instructions, per-doctor favourites and templates), advice, investigations ordered (push to Lab/Radiology), referral, next visit, sick-leave certificate, letterhead print, full EMR history with attachments.

### Phase 11 — Laboratory
Test catalogue (parameters, units, reference ranges by age/sex, methods, profiles), order → sample collection (barcode label) → in-process → result entry (auto H/L/critical flags) → pathologist verification → release; packages, TAT tracking, result comparison charts, signed PDF with QR verification, outsourced labs, billing hook.

### Phase 12 — Radiology & imaging
Modality masters (X-ray, USG, CT, MRI, ECG), order, scheduling, technician workflow, radiologist reporting with templates, image/DICOM attachments, report PDF, billing hook.

### Phase 13 — IPD
Admission (OPD / emergency / direct), bed allotment with a **live ward bed-status board** (vacant/occupied/reserved/cleaning), transfers with history, automatic daily charge posting (bed, nursing, consultant visit), nursing notes & vitals chart, intake/output, medication administration record, diet orders, consent forms, death register, **discharge summary builder** + final bill + gate pass.

### Phase 14 — Operation theatre & Emergency
**OT:** theatre masters, surgery catalogue, resource-timeline booking, surgical team, pre-op checklist, consent, implant/consumable consumption from inventory, OT notes, post-op orders, package pricing.
**Emergency:** colour-coded ESI triage, rapid partial registration, casualty register, MLC flag + police report fields, ambulance link, convert-to-admission.

### Phase 15 — Pharmacy
Medicine master (generic, brand, strength, form, manufacturer, rack, reorder level), suppliers, PO → GRN → purchase invoice → payment, **batch & expiry tracking with FEFO dispensing**, stock ledger, inter-store transfers, POS counter sale with barcode scan, dispense straight from an EMR prescription, customer & supplier returns, near-expiry alerts, stock adjustment, day-book and margin report.

### Phase 16 — Inventory, store & assets
Non-medicine items, categories, units, departmental **requisition → approval → issue**, stock in/out, min-level alerts, physical count & variance, fixed-asset register (value, depreciation, warranty, AMC), maintenance logs, barcode labels.

### Phase 17 — Patient billing & finance
Charge posting from every module, OPD bill, IPD running + interim bills, packages, advances & refunds, discounts with reason + approval, taxes, split payments (cash/card/mobile/bank/cheque), receipt & invoice print, dues and follow-up, **insurance / TPA / corporate accounts** (eligibility, pre-auth, claim submission, co-pay split, status tracking, settlement, write-off), doctor commission calculation, daily collection + counter/shift closing, refund register, credit notes.
**Done when:** one patient's OPD → lab → pharmacy → IPD journey reconciles into a single bill and receipt.

### Phase 18 — Blood bank & ambulance
**Blood bank:** donors, camps, donation, screening, component separation, stock by group/component with expiry, cross-match, issue, request queue, shortage alerts.
**Ambulance:** vehicles, drivers, availability calendar, dispatch, trip log (distance/fuel/charges), maintenance records, billing hook.
*(Optional here: diet & kitchen, housekeeping/laundry, enquiry & complaint log, visitor gate pass.)*

### Phase 19 — HR & payroll
Employee master, contracts & documents, attendance (manual / device CSV / biometric API), shift roster, leave types → application → approval → balance, holidays, salary structures, payroll run with payslip PDF, loans & advances, overtime, increments, exit, HR reports.

### Phase 20 — Reports & analytics
Role-aware dashboards on theme-driven Chart.js: today's OPD/IPD/revenue/occupancy KPIs, revenue trend, department-wise income, doctor-wise patients & earnings, bed occupancy % and ALOS, lab TAT, pharmacy sales & stock value, expiry exposure, dues ageing, claim pipeline, census & diagnosis stats, attendance. Plus a **report centre**: filters, date-range presets, branch/department scoping, Excel/PDF/CSV export, schedule-to-email via Celery.

### Phase 21 — Notifications & patient portal
Template manager (SMS/email/WhatsApp with placeholders) **per tenant**, event triggers (appointment confirmed/reminder, report ready, admission, discharge, dues, low stock, birthday), provider adapters (SMTP, bulk SMS, Twilio/WhatsApp) with per-tenant credentials, delivery log + retries, notification bell.
**Portal:** patient register/login on the hospital's own subdomain and branding, book appointments, view prescriptions & lab reports, download invoices, online payment (SSLCommerz/Stripe-ready), profile & family members.

### Phase 22 — REST API
DRF v1 with JWT, **tenant resolved from the token** and enforced by the same manager; patients, appointments, EMR read, lab results, billing, inventory; pagination/filtering/throttling **per tenant**; OpenAPI + Swagger; outbound webhooks; API-key management screen; `docs/API.md`.

### Phase 23 — Security, audit & quality
**Done 2026-12-19.** The audit trail is its own app (not tenant-owned, like sign-in activity),
written from model signals with the request remembered by middleware. Restore works from the
trail's copy of a deleted row; the soft delete that patients and notes already had stays.
Encrypted fields wait on the `cryptography` package (see the changelog).
Full audit trail (who, what, before/after, IP, tenant), soft delete + restore, patient-record access log, password policy, session timeout, rate limiting, CSRF/CSP/HSTS/secure cookies, encrypted sensitive fields, upload validation + AV hook, **the full cross-tenant isolation suite** (every model, every list view, every API route, media URLs, Celery tasks, exports), per-tenant data export (GDPR-style) and hard-delete, backup command with rotation + a restore drill, pytest ≥70% coverage, factory-boy, CI workflow.

### Phase 24 — Deployment & documentation
**Done 2026-12-19.** Caddy instead of nginx in the Compose file, because it can fetch a
certificate on demand for a custom domain after asking Django; nginx stays for the systemd
install. Custom domains pass a host check in middleware, since `ALLOWED_HOSTS` cannot grow while
the site runs.
Docker Compose (web, db, redis, worker, beat, nginx) or Gunicorn + Nginx + systemd; **wildcard DNS `*.yourdomain.com` + wildcard TLS**, custom-domain onboarding (CNAME + on-demand cert); static via WhiteNoise/Nginx; Celery worker + beat units; log rotation; `.env.production`; zero-downtime deploy script; `docs/DEPLOY.md`, `docs/USER_GUIDE.md` (role-wise), `docs/TENANT_ONBOARDING.md`; `seed_demo` for a full demo hospital.

---

## 7. Cross-cutting deliverables

* `manage.py seed_demo --tenants 3` — three hospitals with different palettes and logos, 40 staff, 500 patients, appointments, labs, bills and stock each, so every screen and the isolation tests have real data.
* `manage.py bootstrap_presets` — the 10 built-in palettes.
* `manage.py provision_tenant --name "X Hospital" --slug x --plan pro`
* `manage.py tenant_export --tenant x` / `tenant_purge --tenant x`
* Rules that never bend: every list is server-side DataTables · every FK input is Select2 AJAX · every colour is a CSS variable · every business model is `TenantOwnedModel`.

### MediPOS in the hospital (asked for on 2026-12-19, before Phase 23)
MediPOS (`E:\medipos`) is the same company's pharmacy-shop SaaS. Its features are **rebuilt on this
system's own tenants, users, patients and stock**, not copied in: both have apps called `accounts`,
`billing`, `inventory`, `core` and `tenants`, and two user models cannot share one database. The
hospital's pharmacy stays the one pharmacy, so a sale can still go on a patient's bill. Medicine shops
that are not hospitals can sign up for a **pharmacy-only plan** and see only the pharmacy.

- **M1 — Plans that decide what is there, and the medicine list.** *Done 2026-12-19.* Plan modules decide the menu and
  the pages (today only the portal and the API check them); a pharmacy-only plan and sign-up for shops;
  the platform-wide medicine catalogue with DGDA's register (about 41,000), adopted into a hospital's
  own list; dosage forms, pack sizes (piece, strip, box), racks; barcode labels.
- **M2 — The POS.** *Done 2026-12-19.* Full-screen counter: best sellers, search and scan, sell by piece, strip or box,
  FEFO with batch override, line and cart discounts, VAT, rounding, split payment (cash, card, bKash,
  Nagad, bank), change; hold and recall; Rx confirmation; 58/80 mm and A4 receipts; keyboard shortcuts.
  **Cash registers**: open with a float, Z-report, close by counted cash, tied to the billing shift.
- **M3 — Customers, dues, offers.** *Done 2026-12-19.* Walk-in or customer (a patient, or a shop customer who is not one);
  credit limit, default discount, a running ledger, due collection; promotions; quotations sold later in
  the POS; loyalty points; the bill link by SMS.
- **M4 — Shelf work.** *Done 2026-12-19.* Expiring and expired stock with write-off and return to supplier, low stock with
  a suggested order, damage write-offs, stock counts with found and missing value, transfer requests.
- **M5 — The POS without internet.** *Done 2026-12-19.* The till keeps its own copy and a queue of sales, sent when the
  line is back, each counted once.
- **M6 — Shop reports and moving a MediPOS shop across.** *Done 2026-12-19.* MediPOS's reports that the hospital lacks;
  a command that brings one MediPOS pharmacy's medicines, stock, suppliers, customers and dues across.

Left out because the hospital has its own: HR and payroll, messages, the platform console,
subscriptions. Also left out for now: MediPOS's double-entry books (the hospital has none, and adding
them is a decision for all its money, not only the pharmacy's), the branch audits and the support
assistant. Phase 23 brings the audit log. Bangla came with M1 and M2 (2026-12-19), for the whole system.

Decided while building M3 and M4: a shop customer's dues are their own account (`Sale.due`), apart
from a patient's "on credit" bill, and a due brought in goes in the open drawer like a sale; a
customer's usual discount and a running promotion need no reason, only what is given beyond them;
points are earned and spent per store, on what was paid; a quotation keeps the day's prices to show,
and the till prices it again from the shelves when it is sold; a return comes off the account first,
then points, then cash; a stock count moves each batch only by what was found or missed, so the shop
can sell while it counts; a suggested order covers 30 days at the last 30 days' rate, and never less
than the shelf rule's own quantity; the bill link in an SMS is signed, opens without signing in, and
says nothing but the bill.

Decided while building M5 and M6: every basket has its own id from the start, so a sale pressed
twice, or sent again after its answer was lost, is one sale; a sale made without internet goes,
when it is sent, into the open register of whoever made it, at the time it was sold (no more than
seven days back, and not ahead of the server's clock by more than ten minutes); the till's total
must still match the server's, so a price that moved meanwhile leaves the sale waiting for
somebody rather than charging what nobody saw; a customer's account, points and quotations need the
server and are not offered without it; the shop reports count over-the-counter sales only, VAT is
not profit, and cost is what each line's batch cost; the import reads MediPOS's `dumpdata`, never
its database, matches before it adds, and gives a customer with no limit in MediPOS a limit of
what they already owe.

Decided while building M1 and M2: a hospital with no plan has every module (an existing hospital
loses nothing); racks stay per store (a shelf rule), not on the medicine; the till sells only into
an open cash register, which is the billing counter's shift, so one drawer is counted once; the
Pharmacy plan's ৳1,500 a month is a placeholder until pricing is decided.

### Plans of their own, check-in and the books (asked for on 2026-12-19, after MediPOS)

A business may buy a part of the system on its own, as a medicine shop already buys the pharmacy;
each person sees only what their plan and their roles allow, and a full admin sees all of it.

- **P1 — Inventory, HR and payroll, and Accounts as plans.** Plans with those modules alone. Sign-up
  for a business that sees no patients; the menu, the dashboard and the report centre show only
  the plan's modules (the report centre showed every clinical report to a shop until now).
- **P2 — Check in and check out.** Staff check themselves in and out from the dashboard and their
  own page; it is a clock time like the machine's, and makes the day's attendance, lateness and
  overtime the same way. HR sees who is in today. Payroll (structures, loans, runs, payslips, the
  bank file) is already built in Phase 19 and reads that attendance.
- **P3 — Accounts.** Double-entry books, rebuilt from MediPOS's: money accounts (cash, bank, bKash),
  a chart of accounts, journal entries posted by themselves from bills and payments, pharmacy sales
  and returns, deliveries and supplier payments, payroll, and expenses entered by hand; the trial
  balance, profit and loss, balance sheet, cash flow and an account's ledger. This reopens what M6
  left out ("MediPOS's double-entry books"), now that it is asked for.

**Done 2026-12-19.** Decided while building: a money account is a way of paying the hospital
already keeps, so a bKash receipt lands in bKash without choosing it twice; a pharmacy sale put
on a patient's bill is the bill's to post, only its stock leaving is the pharmacy's; stock is
posted a day and a kind at a time; a posting that fails is logged rather than stopping a bill or
a sale, and `rebuild_books` puts the books right.

---

## 8. Execution order

**Critical spine:** 0 → 1 → 2 → 3 → 6 → 7 → 8 → 9 → 10. Nothing else works without it, and Phase 3 lands the white-label theme early so every screen built afterwards inherits it.
Phase 4 (platform console) and 5 (signup) can slot in any time after Phase 3 — build them before you demo to a hospital.
Phases 11–19 by business priority. 20–22 are value-adds. 23–24 always last.

---

## 9. Still open

1. Database: PostgreSQL, or MySQL if the server is shared hosting like WaRa BD?
2. ~~Bangla UI — from which phase?~~ Done with M1 and M2: English and Bangla throughout.
3. Currency/tax (BDT + VAT?) and Bangladesh-specific fields: NID validation, BMDC registration no, MLC/police report format, birth & death certificate formats?
4. SMS/WhatsApp gateway and online payment gateway for both patient payments and SaaS subscription payments?
5. Pricing model for plans — per hospital, per bed, per user, or per branch?
6. Any design/screenshot reference to match, like the Doorsoft demo you used for MediPOS?
