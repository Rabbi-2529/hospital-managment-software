"""The console's own sidebar.

Separate from `apps.core.navigation` on purpose: that menu is built from a hospital's
permissions, and the console has no hospital.
"""

from django.urls import NoReverseMatch, reverse

CONSOLE_MENU = [
    {"label": "Overview", "key": "platform_home", "icon": "bi-speedometer2", "url": "platform:home"},
    {
        "label": "Customers",
        "children": [
            {
                "label": "Hospitals",
                "key": "platform_tenants",
                "icon": "bi-hospital",
                "url": "platform:tenant_list",
                "perm": "tenants.view_tenant",
            },
            {
                "label": "Usage against plan",
                "key": "platform_usage",
                "icon": "bi-bar-chart-line",
                "url": "platform:usage",
                "perm": "tenants.view_tenant",
            },
            {
                "label": "Signups & demos",
                "key": "platform_signups",
                "icon": "bi-person-plus",
                "url": "platform:signup_list",
                "perm": "public.view_signuprequest",
            },
        ],
    },
    {
        "label": "Money",
        "children": [
            {
                "label": "Plans",
                "key": "platform_plans",
                "icon": "bi-tags",
                "url": "platform:plan_list",
                "perm": "subscriptions.view_plan",
            },
            {
                "label": "Invoices",
                "key": "platform_invoices",
                "icon": "bi-receipt",
                "url": "platform:invoice_list",
                "perm": "subscriptions.view_platforminvoice",
            },
        ],
    },
    {
        "label": "Operations",
        "children": [
            {
                "label": "Support inbox",
                "key": "platform_tickets",
                "icon": "bi-life-preserver",
                "url": "platform:ticket_list",
                "perm": "platform.view_supportticket",
            },
            {
                "label": "Announcements",
                "key": "platform_announcements",
                "icon": "bi-megaphone",
                "url": "platform:announcement_list",
                "perm": "platform.view_announcement",
            },
            {
                "label": "View-as log",
                "key": "platform_audit",
                "icon": "bi-eye",
                "url": "platform:impersonation_log",
                "perm": "platform.view_impersonationsession",
            },
            {
                "label": "Licence",
                "key": "platform_licence",
                "icon": "bi-key",
                "url": "platform:licence",
                "perm": "licensing.view_installedlicence",
            },
        ],
    },
    {
        "label": "Settings",
        "children": [
            {
                "label": "System name & logo",
                "key": "platform_identity",
                "icon": "bi-palette",
                "url": "platform:identity",
                "perm": "platform.change_platformidentity",
            },
            {
                "label": "Apps to download",
                "key": "platform_apps",
                "icon": "bi-phone",
                "url": "platform:apps",
                "perm": "platform.change_appdownload",
            },
        ],
    },
]


def build_console_menu(user, active_key=""):
    sections = []
    for item in CONSOLE_MENU:
        children = item.get("children")
        if children is None:
            url = _resolve(item)
            if url and _visible(item, user):
                sections.append({**item, "resolved_url": url, "is_active": item.get("key") == active_key})
            continue
        allowed = []
        for child in children:
            url = _resolve(child)
            if url and _visible(child, user):
                allowed.append({**child, "resolved_url": url, "is_active": child.get("key") == active_key})
        if allowed:
            sections.append({**item, "children": allowed})
    return sections


def _visible(item, user):
    perm = item.get("perm")
    return not perm or user.has_perm(perm)


def _resolve(item):
    try:
        return reverse(item["url"])
    except NoReverseMatch:
        return None
