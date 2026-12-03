"""Prepare and send model deprecation notifications."""

import calendar
import re
from dataclasses import dataclass
from datetime import date

from django.conf import settings
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from ai_gateway.models import Key, ModelDeprecationNotification
from data_platform_app.services import GovUKNotificationsService
from data_platform_app.utils import build_base_url


@dataclass(frozen=True)
class ModelDeprecation:
    identifier: str
    name: str
    provider: str
    retirement_date: date


def _key_link(key: Key, base_url: str) -> str:
    name = " ".join(key.name.split())
    name = re.sub(r"([\\`*_{}\[\]()<>#!|])", r"\\\1", name)
    path = reverse("ai_gateway:key_detail", kwargs={"uuid": key.project.uuid, "pk": key.pk})
    return f"* [{name}]({base_url}{path})"


@transaction.atomic
def send_model_deprecation_notification(
    notification: ModelDeprecationNotification,
    model: ModelDeprecation,
    notifications_service: GovUKNotificationsService,
) -> bool:
    """Send an eligible notice and record Notify acceptance; return whether it was sent."""
    notification = (
        ModelDeprecationNotification.objects.select_for_update()
        .select_related("project", "recipient")
        .get(pk=notification.pk)
    )
    if notification.sent_at:
        return False

    project = notification.project
    recipient = notification.recipient
    if not recipient.is_active or not project.memberships.filter(user=recipient).exists():
        return False

    deprecated_keys = [
        key
        for key in project.ai_gateway_keys.select_related("project").order_by("name", "pk")
        if isinstance(key.models, list) and model.identifier in key.models
    ]
    if not deprecated_keys:
        return False

    validate_email(recipient.email)
    base_url = build_base_url(settings.APP_ENV)
    retirement_date = model.retirement_date
    notification.email_address = recipient.email
    notification.notify_notification_id = notifications_service.send_email(
        email_address=notification.email_address,
        template_id=settings.NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID,
        personalisation={
            "model_name": model.name,
            "model-ID": model.identifier,
            "provider_name": model.provider,
            "date": (
                f"{retirement_date.day} {calendar.month_name[retirement_date.month]} "
                f"{retirement_date.year}"
            ),
            "project_name": project.name,
            "project_url": f"{base_url}{project.get_absolute_url()}",
            "api_keys": "\n".join(_key_link(key, base_url) for key in deprecated_keys),
        },
    )
    notification.sent_at = timezone.now()
    notification.save(
        update_fields=["email_address", "notify_notification_id", "sent_at", "modified"]
    )

    return True
