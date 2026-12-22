"""Send model retirement notices to affected project members."""

from collections import defaultdict
from datetime import date

import sentry_sdk
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from ai_gateway.client import AIGatewayClient
from ai_gateway.exceptions import AIGatewayError
from ai_gateway.model_deprecations import ModelDeprecation, send_model_deprecation_notification
from ai_gateway.models import Key, ModelDeprecationNotification
from data_platform_app.feature_flags import feature_enabled
from data_platform_app.services import GovUKNotificationError, GovUKNotificationsService


class Command(BaseCommand):
    help = "Send model deprecation notices to affected project members."

    def handle(self, *args, **options):
        if not settings.NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID:
            raise CommandError("Missing Notify setting: NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID")

        if not feature_enabled("FEATURE_MODEL_DEPRECATION_EMAILS"):
            self.stdout.write("Model deprecation emails are disabled.")
            return

        notifications_service = GovUKNotificationsService.from_settings()
        client = AIGatewayClient.from_settings()
        try:
            entries = client.list_model_deprecations()
            if not entries:
                self.stdout.write("No model deprecations found.")
                return
            catalogue = client.list_models_v1_info() if entries else []
            if not catalogue:
                self.stdout.write("No models in catalogue")
                return
        except AIGatewayError as error:
            raise CommandError(f"Failed to retrieve model deprecations: {error}") from error
        finally:
            client.close()

        failed = 0
        sent = 0
        schedules = {}
        invalid_models = set()
        for entry in entries:
            model_name = entry["model_name"]
            deprecation_date = entry["deprecation_date"]
            retirement_date = date.fromisoformat(deprecation_date)
            if model_name in schedules and schedules[model_name] != retirement_date:
                invalid_models.add(model_name)
                failed += 1
                self.stderr.write(
                    self.style.ERROR(f"Conflicting deprecation entries for {model_name}")
                )
            else:
                schedules[model_name] = retirement_date

        catalogue_by_name = {}
        for item in catalogue:
            catalogue_by_name[item["model_name"]] = item

        affected = defaultdict(dict)
        for key in Key.objects.select_related("project").order_by("pk"):
            for model_name in set(key.models) & schedules.keys():
                if model_name not in invalid_models:
                    affected[model_name][key.project_id] = key.project

        for model_name, projects in affected.items():
            retirement_date = schedules[model_name]
            params = catalogue_by_name[model_name]["litellm_params"]
            model = ModelDeprecation(
                identifier=model_name,
                name=params["ai_model_name"],
                provider=params["ai_model_provider"],
                retirement_date=retirement_date,
            )
            for project in projects.values():
                memberships = project.memberships.filter(user__is_active=True).select_related(
                    "user"
                )
                for membership in memberships:
                    recipient = membership.user
                    notification, _ = ModelDeprecationNotification.objects.get_or_create(
                        project=project,
                        recipient=recipient,
                        model_identifier=model_name,
                        defaults={"email_address": recipient.email},
                    )
                    try:
                        notification_sent = send_model_deprecation_notification(
                            notification, model, notifications_service
                        )

                        if notification_sent:
                            sent += 1
                    except ValidationError:
                        failed += 1
                        self.stderr.write(
                            self.style.ERROR(
                                f"Missing or invalid email for user {recipient.pk} "
                                f"in project {project.pk}"
                            )
                        )
                    except GovUKNotificationError as error:
                        sentry_sdk.capture_exception(error)
                        failed += 1
                        self.stderr.write(
                            self.style.ERROR(
                                f"Failed to send notification {notification.pk}: {error}"
                            )
                        )

        self.stdout.write(f"Sent {sent} model deprecation notice(s); failed {failed} check(s).")
        if failed:
            raise CommandError(f"Failed {failed} model deprecation check(s).")
