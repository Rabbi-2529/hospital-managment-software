# Bringing a new hospital on

From signing to the first patient: what the platform team does, and what the hospital does.

## 1. Create the hospital

Either way gives the hospital its subdomain, standard roles, starter lists and an administrator.

- **Console:** Platform → Hospitals → New hospital. Choose the name, the slug (its subdomain and
  folder: `lakeview` → `lakeview.example.com`), the palette, the plan, and the administrator's
  email. The administrator gets a link to set a password.
- **Command line:**

  ```bash
  python manage.py provision_tenant --name "Lakeview General Hospital" --slug lakeview \
      --admin-email admin@lakeview.com.bd --plan hospital --palette clinical-teal
  python manage.py seed_masters lakeview          # starter lists; --demo adds wards and beds
  ```

- **Self-serve:** the public site's sign-up form, once the email is confirmed.

The slug cannot be changed later without moving the hospital's uploads: pick it with them.

## 2. The plan

Platform → Hospitals → the hospital → Plan. A plan decides which parts of the system they see
(clinical, pharmacy, inventory, HR and payroll, accounts); Modules on the same page switches
single parts on or off. Extend gives days of access while an invoice is outstanding.

## 3. Their own domain (optional)

1. They add a DNS record at their domain registrar:

   ```
   care.lakeview.com.bd.   CNAME   example.com.
   ```

2. Check it has spread: `dig +short care.lakeview.com.bd` shows `example.com.` and the server's
   address.
3. Platform → Hospitals → the hospital → Domains: add `care.lakeview.com.bd`, tick **Verified**,
   and mark it **Primary** if links and emails should use it.
4. **Caddy (Docker):** nothing else. The first visit gets a certificate, after Caddy asks
   `/.well-known/hms-domain-check/` and Django says yes for a verified domain.
   **nginx:** `certbot certonly --nginx -d care.lakeview.com.bd`, then a server block for it
   like the one in `deploy/nginx/hms.conf`.

Production must have `CUSTOM_DOMAINS_ENABLED=True`; a domain that is not verified gets
"Unknown host" and no certificate. Until DNS is confirmed, leave Verified off.

## 4. What the hospital's administrator does first

1. **Settings → Branding:** logo, colours, name on printouts, the print header.
2. **Master data:** branches, departments, services and prices, wards and beds, payment modes,
   taxes, discount reasons.
3. **Administration → Staff:** add people and give them roles. Roles can be copied and
   adjusted; Administration → Roles shows what each can do.
4. **Doctors & staff:** doctors' fees, schedules and availability.
5. **Pharmacy:** stores, medicines (from the DGDA register), suppliers, opening stock.
   Coming from MediPOS: `python manage.py import_medipos --tenant <slug> <export>`.
6. **HR and payroll / Accounts**, if their plan has them: pay heads, leave types, the chart of
   accounts and opening balances.

## 5. Before they go live

- [ ] A test patient registered, seen, billed and paid; the receipt prints.
- [ ] Staff can sign in and each sees only their own menu.
- [ ] The cash counter opens and closes, and the day's report adds up.
- [ ] SMS and email are switched on only with their own gateway details.
- [ ] They know where the audit trail is (Administration → Audit trail).

## 6. Leaving

When a hospital leaves, give them their data and then remove it:

```bash
python manage.py tenant_export --tenant lakeview --output lakeview.zip
python manage.py tenant_purge --tenant lakeview --confirm lakeview
```

The export is JSON per kind of record plus every uploaded file. The purge cannot be undone;
backups taken before it still hold the hospital until the rota removes them.

## A demo to show

`python manage.py seed_demo --tenants 3` makes three furnished hospitals (Lakeview, Green
Valley, Sunrise) with their own palettes and logos, 40 staff, 500 patients, a month of
clinics, lab orders, bills and pharmacy stock each. Sign in as `admin@<slug>.demo`. Use it on a
demo server only.
