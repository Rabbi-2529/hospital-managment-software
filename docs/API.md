# REST API

For connecting another system to one hospital's records: an accounts package, a website, a mobile
app. Every field of every call is described at `/api/docs/`, and as OpenAPI 3 at `/api/schema/`.
This page is what those cannot tell you.

Addresses start with `/api/v1/` and end with a slash. Everything sent and answered is JSON.

## Switching it on

The hospital's plan has to include **REST API**, or the platform console has to allow it for that
hospital. After that, an administrator finds **API keys**, **Apps signed in** and **Webhooks** under
**Other systems** in the menu.

## Which hospital

The key or token decides. No call names a hospital, and a record of another one is answered with 404,
just like a record that does not exist. Being signed in to the website counts for nothing here.

## A key, for another system

Make one under **API keys > Make a key**. It is shown once. Send it with every call:

```
curl https://your-address/api/v1/patients/?search=rahima -H "Authorization: Bearer hms_..."
```

Use one key for each system, with only what it needs. Nobody can give a key more than they may do
themselves. A key goes on working when the person who made it leaves: it belongs to the hospital.

| A key with | may |
| --- | --- |
| `directory:read` | see branches, departments, doctors and services |
| `patients:read` | see patients' details |
| `patients:write` | register patients and change their details |
| `appointments:read` | see appointments and free times |
| `appointments:write` | book, move and cancel |
| `records:read` | read allergies, conditions, signed notes, prescriptions, vital signs and stays |
| `lab:read` | read laboratory orders, and results once released |
| `billing:read` | see issued bills and receipts |
| `stock:read` | see stock in the store and the pharmacy |

Keep keys on a server. A key inside a web page or a mobile app belongs to whoever opens it. Pages
on another site cannot call the API from the browser; have your server do it.

## A token, for an app staff sign in to

`POST /api/v1/auth/token/` with `email`, `password` and, if you like, `device`:

```json
{"access": "eyJ...", "expires_in": 900, "refresh": "hmr_..."}
```

Send `access` as the bearer. The person may do what their role may. Before it runs out, send
`{"refresh": "..."}` to `/api/v1/auth/refresh/` for a new pair.

**A refresh token works once.** Using one a second time signs the app out, because it means there are
two copies. So store the new one before you use it, and never refresh twice at the same moment.

`POST /api/v1/auth/sign-out/` ends it. So do a new password, a closed account, and the hospital signing
the app out. All of them work at once, and not when the token would have run out.

`GET /api/v1/me/` says who is calling and what they may do, for keys and tokens alike.

## What there is

| Address | What | Change |
| --- | --- | --- |
| `/branches/` `/departments/` `/services/` | the hospital itself | |
| `/doctors/` | doctors, and `/doctors/{id}/slots/?date=` for their free times | |
| `/patients/` | patients, with `/allergies/` and `/conditions/` under each | register, change |
| `/appointments/` | appointments | book, `/reschedule/`, `/cancel/` |
| `/consultations/` `/prescriptions/` `/vitals/` | medical records | |
| `/admissions/` | stays in the hospital | |
| `/lab-tests/` `/lab-orders/` | the laboratory | |
| `/bills/` `/receipts/` | billing | |
| `/items/` `/item-stock/` | the store | |
| `/medicines/` `/medicine-stock/` | the pharmacy | |

Some things are left out until they are ready: a consultation until the doctor signs it, a bill until it
is issued. A laboratory order is there from the start, with `results` null until the report is released.

Money is text (`"1250.00"`), so that no program rounds it. Times carry their offset
(`2027-01-12T10:30:00+06:00`).

## Lists

```json
{"count": 132, "next": "https://.../patients/?page=2", "previous": null, "results": []}
```

`page` and `page_size` (25, at most 100) move through it. `ordering=-updated_at` sorts it.

**To keep a copy up to date**, ask for `?updated_since=<time>&ordering=updated_at`, follow `next` to the
end, and start the next round from the largest `updated_at` you saw. You will see that last record again.
Nothing is said about records that were deleted.

## Registering a patient

`POST /patients/` answers 409 with the code `possible_duplicate` when somebody like them is there
already, and lists them in `matches`. Use that record, or send it again with
`"confirm_duplicate": true`. Families share a telephone, so it is a question and not an error. It also
means that trying again after a lost answer does not register somebody twice.

## Booking

Read the doctor's slots, and send the `start` of one as `start_at`:

```json
{"patient": 41, "doctor": 3, "start_at": "2027-01-12T10:30:00+06:00", "reason": "Cough"}
```

It is refused with 409 for the same reasons as at the desk: the time is full, past or not one of the
doctor's, or the patient is booked with them that day already. The patient gets the usual message about it.

## When it does not work

```json
{"error": {"code": "invalid", "message": "Some of what was sent is not right.", "fields": {"phone": ["..."]}}}
```

Act on `code`, which does not change. `message` is for a person.

| Status | Code | What to do |
| --- | --- | --- |
| 400 | `invalid`, `parse_error` | Correct it. `fields` says what. |
| 401 | `not_authenticated`, `authentication_failed`, `wrong_password` | Refresh, or sign in again. |
| 403 | `not_allowed` | The key or role may not do this. |
| 403 | `read_only` | The subscription has run out. Reading still works. |
| 403 | `hospital_locked`, `not_in_plan` | The hospital has to sort it out with us. |
| 404 | `not_found` | It is not there, or not this hospital's. |
| 409 | `conflict`, `possible_duplicate`, `merged` | A rule says no. Show `message`. |
| 429 | `throttled` | Wait `Retry-After` seconds. |
| 500 | `our_fault` | Try later. |

Each key or person may make 120 calls a minute, and a hospital 600 altogether. `X-RateLimit-Remaining`
and `X-RateLimit-Reset` (seconds) come with every answer.

## Webhooks

Give an address that starts with `https://`, and it is told within about a minute of each of these:

| Event | When |
| --- | --- |
| `patient.registered` | a patient was registered |
| `appointment.booked` `appointment.moved` `appointment.cancelled` | an appointment changed |
| `lab_report.released` | a laboratory report was released |
| `admission.started` `admission.ended` | a patient came in, or went home |
| `bill.issued` | a bill was issued |
| `payment.received` | money was taken, for a bill or as a deposit |

```json
{"id": "6f1c...", "event": "bill.issued", "created_at": "2027-01-12T10:31:04+06:00",
 "hospital": "alpha", "data": {"type": "bill", "id": 88, "url": "/api/v1/bills/88/"}}
```

It says nothing about the patient. Read the `url` with a key.

* **Answer with any 2xx within 15 seconds**, and do the work afterwards.
* **The same message can come twice.** Remember the `id`s you have dealt with. Nor is the order promised:
  read the record for how things are now.
* Anything else is tried again after 1 minute, 5 minutes, 30 minutes, 2, 6, 12 and 12 hours. An address
  that answers nothing for three days is switched off, and the administrators are told.

**Check the signature**, or anybody who learns the address can send you messages. `HMS-Signature` is
`t=<seconds>,v1=<hex>`, where `v1` is the HMAC-SHA256 of `<t>.<body>` with the webhook's secret:

```python
import hashlib, hmac, time

def is_from_the_hospital(secret, header, body):  # body: the bytes as they came
    parts = dict(part.split("=", 1) for part in header.split(","))
    ours = hmac.new(secret.encode(), parts["t"].encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(ours, parts["v1"]) and abs(time.time() - int(parts["t"])) < 300
```

## For whoever adds to it

* A new endpoint goes in `apps/api/urls.py`. It has to name a permission for every action, and that
  permission has to be in a scope in `apps/api/scopes.py`. Tests fail the build otherwise.
* Every list is checked against another hospital's key by `tests/test_api.py`, as soon as the
  `everything` fixture makes one of it.
* Fields are written out in `apps/api/serializers.py`. A new column on a model is not given out by itself.
* Write through the services, as the pages do, so that both refuse the same things.
* What is given out today stays. Add fields freely; to take one away or change what it means, make a `v2`.
