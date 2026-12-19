from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardMixin
from apps.core.pages import EditPage, ListPage, SectionMixin, badge_column, open_column
from apps.core.throttle import allow
from apps.patients.models import Patient

from . import channels, outbox
from .forms import ChoiceForm, GatewayForm, TestForm, WordingForm
from .models import Channel, ContactChoice, Gateway, Message, MessageState, MessageTemplate, Notice
from .wording import ALWAYS, EVENTS, fill, sms_parts


class MessagesMixin(SectionMixin):
    section = (_("Messages to patients"), "notifications:messages")
    section_permission = "notifications.view_message"


class OwnNoticesMixin(SectionMixin, DashboardMixin):
    """What the bell has said to this person. Nobody sees anybody else's."""

    permission_required = ()
    page_title = _("Notices")
    active_menu = ""

    def has_permission(self):
        return True

    def rows(self):
        return Notice.objects.filter(user=self.request.user)


class NoticesView(OwnNoticesMixin, View):
    def get(self, request):
        page = Paginator(self.rows(), 30).get_page(request.GET.get("page"))
        return self.page("notifications/notices.html", {"rows": page})

    def post(self, request):
        self.rows().unread().update(read_at=timezone.now())
        return redirect("notifications:notices")


class NoticeOpenView(OwnNoticesMixin, View):
    """Reading one, and going to what it is about."""

    def get(self, request, pk):
        notice = get_object_or_404(self.rows(), pk=pk)
        if notice.read_at is None:
            notice.read_at = timezone.now()
            notice.save(update_fields=["read_at", "updated_at"])
        # Only ever written by our own code. Checked all the same, since it is a redirect.
        safe = notice.url and url_has_allowed_host_and_scheme(notice.url, allowed_hosts=None)
        return redirect(notice.url if safe else "notifications:notices")


class MessageTable(ServerSideDataTableView):
    model = Message
    permission_required = "notifications.view_message"
    export_filename = "messages"
    columns = [
        DataTableColumn("created_at", title=_("Written"), searchable=False),
        DataTableColumn(
            "event", title=_("About"), searchable=False, render=lambda row, _v: row.get_event_display()
        ),
        DataTableColumn(
            "patient",
            title=_("Patient"),
            field="patient__full_name",
            render=lambda row, _v: row.patient.full_name if row.patient else "",
        ),
        DataTableColumn("to", title=_("To")),
        DataTableColumn(
            "channel", title=_("By"), searchable=False, render=lambda row, _v: row.get_channel_display()
        ),
        badge_column("state"),
        DataTableColumn("error", title=_("Why"), orderable=False),
        open_column("notifications:message"),
    ]

    def get_base_queryset(self):
        rows = super().get_base_queryset().select_related("patient")
        show = self.request.GET.get("show")
        if show == "waiting":
            return rows.filter(state__in=(MessageState.QUEUED, MessageState.SENDING))
        return rows.filter(state=show) if show in MessageState.values else rows


class MessageListView(MessagesMixin, ListPage):
    permission_required = "notifications.view_message"
    table = MessageTable
    data_url = "notifications:messages_data"
    page_title = _("Messages sent")
    active_menu = "messages"
    filters = (
        ("", _("All")),
        ("waiting", _("Waiting")),
        ("sent", _("Sent")),
        ("failed", _("Failed")),
        ("skipped", _("Not sent")),
    )

    def page(self, template, context, status=200):
        return super().page(template, {**context, "breadcrumbs": [{"label": self.page_title}]}, status)


class MessageView(MessagesMixin, View):
    permission_required = "notifications.view_message"
    active_menu = "messages"
    page_title = _("Message")

    def get(self, request, pk):
        message = get_object_or_404(Message.objects.select_related("patient"), pk=pk)
        return self.page("notifications/message.html", {"message": message})

    def post(self, request, pk):
        message = get_object_or_404(Message, pk=pk)
        if not request.user.has_perm("notifications.resend_message"):
            raise PermissionDenied
        if message.can_go_again and (message.patient is None or outbox.may_write_to(message.patient)):
            message = outbox.send_again(message)
            if message.state == MessageState.SENT:
                messages.success(request, _("Sent."))
            else:
                messages.error(request, message.error or _("It did not go."))
        else:
            messages.error(request, _("That one cannot be sent again."))
        return redirect(message.get_absolute_url())


class WordingListView(MessagesMixin, View):
    permission_required = "notifications.view_messagetemplate"
    active_menu = "wording"
    page_title = _("What messages say")

    def get(self, request):
        own = {(row.event, row.channel): row for row in MessageTemplate.objects.all()}
        usable = {channel: channels.can_send(channel) for channel in Channel}
        rows = []
        for event in EVENTS.values():
            cells = []
            for channel in Channel:
                row = own.get((event.key, channel))
                goes = row.is_active if row else channel in event.starts_on
                cells.append(
                    {
                        "channel": channel,
                        "goes": goes,
                        "own": row is not None,
                        "stuck": goes and not usable[channel],
                    }
                )
            rows.append({"event": event, "cells": cells})
        return self.page(
            "notifications/wording.html",
            {
                "rows": rows,
                "channels": list(Channel),
                "missing": [channel.label for channel in Channel if not usable[channel]],
            },
        )


class WordingView(MessagesMixin, EditPage):
    """One message on one channel, with what it looks like filled in."""

    permission_required = "notifications.change_messagetemplate"
    form_class = WordingForm
    template = "notifications/wording_form.html"
    active_menu = "wording"
    page_title = _("Message")
    crumb = (_("What messages say"), "notifications:wording")

    def has_permission(self):
        self.event = EVENTS.get(self.kwargs["event"])
        self.channel = self.kwargs["channel"]
        if self.event is None or self.channel not in Channel.values:
            raise Http404
        return super().has_permission()

    def row(self):
        found = MessageTemplate.objects.filter(event=self.event.key, channel=self.channel).first()
        return found or MessageTemplate(
            tenant=self.request.tenant,
            event=self.event.key,
            channel=self.channel,
            subject=self.event.subject if self.channel == Channel.EMAIL else "",
            body=self.event.body,
            is_active=self.channel in self.event.starts_on,
        )

    def extra(self):
        row = self.row()
        values = {
            **outbox.common_values(self.request.tenant),
            "patient": "Rahima Khatun",
            "doctor": "Dr. Kamal Hossain",
            "date": "12 Jan 2027",
            "time": "10:30 AM",
            "branch": self.request.branch.name if self.request.branch else "",
            "report": _("laboratory report"),
            "number": "LAB-000123",
            "ward": _("General ward"),
            "bed": "12",
            "bill": "INV-000123",
            "amount": "1,250.00",
            "code": "482913",
        }
        text = fill(row.body, values)
        return {
            "page_title": self.event.label,
            "channel_label": Channel(self.channel).label,
            "words": [*ALWAYS, *self.event.words],
            "example": text,
            "parts": sms_parts(text) if self.channel == Channel.SMS else 0,
            "is_own": row.pk is not None,
        }

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "reset":
            MessageTemplate.objects.filter(event=self.event.key, channel=self.channel).delete()
            messages.success(request, _("Back to the standard wording."))
            return redirect(request.path)
        return super().post(request, *args, **kwargs)

    def after(self, made):
        return redirect(self.request.path)


class GatewayListView(MessagesMixin, View):
    permission_required = "notifications.view_gateway"
    active_menu = "gateways"
    page_title = _("How messages are sent")

    def get(self, request):
        own = {row.channel: row for row in Gateway.objects.all()}
        rows = [
            {
                "channel": channel,
                "gateway": own.get(channel),
                "shared": channel == Channel.EMAIL and channels.platform_mail_works(),
            }
            for channel in Channel
        ]
        return self.page("notifications/gateways.html", {"rows": rows})


class GatewayView(MessagesMixin, EditPage):
    permission_required = "notifications.change_gateway"
    form_class = GatewayForm
    template = "notifications/gateway.html"
    active_menu = "gateways"
    page_title = _("Gateway")
    crumb = (_("How messages are sent"), "notifications:gateways")
    done = _("Saved. Send yourself a test before relying on it.")

    def has_permission(self):
        self.channel = self.kwargs["channel"]
        if self.channel not in Channel.values:
            raise Http404
        return super().has_permission()

    def row(self):
        found = Gateway.objects.filter(channel=self.channel).first()
        return found or Gateway(
            tenant=self.request.tenant,
            channel=self.channel,
            provider={"email": "smtp", "whatsapp": "twilio"}.get(self.channel, "web"),
            port=587 if self.channel == Channel.EMAIL else None,
        )

    def extra(self):
        row = self.row()
        return {
            "page_title": Channel(self.channel).label,
            "gateway": row if row.pk else None,
            "test_form": TestForm(channel=self.channel, **self.form_args()),
        }

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "test":
            return self.test(request)
        return super().post(request, *args, **kwargs)

    def test(self, request):
        gateway = get_object_or_404(Gateway, channel=self.channel)
        form = TestForm(request.POST, channel=self.channel, **self.form_args())
        if not form.is_valid():
            messages.error(request, form.errors["to"][0])
        elif not allow(f"gateway-test:{request.tenant.pk}", times=5, seconds=600):
            messages.error(request, _("That is enough tests for now. Try again in ten minutes."))
        else:
            site = outbox.common_values(request.tenant)["hospital"]
            text = _("This is a test from %(site)s.") % {"site": site}
            message = Message(
                tenant=request.tenant,
                channel=self.channel,
                to=form.cleaned_data["to"],
                subject=_("A test"),
                body=text,
            )
            try:
                channels.send(message, gateway=gateway)
            except channels.SendError as exc:
                messages.error(request, str(exc))
            else:
                Gateway.objects.filter(pk=gateway.pk).update(checked_at=timezone.now())
                messages.success(request, _("The gateway took it. Check that it arrived."))
        return redirect(request.path)

    def after(self, made):
        return redirect(self.request.path)


class PatientView(EditPage):
    """What one patient has been sent, and what they would rather not be."""

    permission_required = "patients.change_patient"
    form_class = ChoiceForm
    template = "notifications/patient.html"
    active_menu = "patients"
    page_title = _("Messages")
    section = (_("Patients"), "patients:list")
    section_permission = "patients.view_patient"

    def has_permission(self):
        self.patient = get_object_or_404(Patient, pk=self.kwargs["pk"])
        return super().has_permission()

    def row(self):
        found = ContactChoice.objects.filter(patient=self.patient).first()
        return found or ContactChoice(tenant=self.request.tenant, patient=self.patient)

    def extra(self):
        return {"patient": self.patient, "sent": self.patient.messages.all()[:30]}

    def after(self, made):
        return redirect(reverse("notifications:patient", args=[self.patient.pk]))
