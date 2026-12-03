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
from data_platform_app.services import GovUKNotificationError, GovUKNotificationsService


class Command(BaseCommand):
    help = "Send model deprecation notices to affected project members."

    def handle(self, *args, **options):
        if not settings.NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID:
            raise CommandError("Missing Notify setting: NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID")

        notifications_service = GovUKNotificationsService.from_settings()
        client = AIGatewayClient.from_settings()
        try:
            entries = client.list_model_deprecations()
            catalogue = client.list_models_v1_info() if entries else []
        except AIGatewayError as error:
            raise CommandError(f"Failed to retrieve model deprecations: {error}") from error
        finally:
            client.close()

        failed = 0
        sent = 0
        schedules = {}
        invalid_models = set()
        for entry in entries:
            model_name = entry.get("model_name")
            deprecation_date = entry.get("deprecation_date")
            provider = entry.get("litellm_provider")
            try:
                if not isinstance(model_name, str) or not model_name or len(model_name) > 512:
                    raise ValueError(
                        "model_name must be a non-empty identifier of at most 512 characters"
                    )
                if not isinstance(deprecation_date, str):
                    raise ValueError(f"Missing deprecation date for {model_name}")
                retirement_date = date.fromisoformat(deprecation_date)
                if deprecation_date != retirement_date.isoformat():
                    raise ValueError(f"Invalid deprecation date for {model_name}")
                if provider is not None and not isinstance(provider, str):
                    raise ValueError(f"Invalid provider for {model_name}")
            except ValueError as error:
                failed += 1
                self.stderr.write(self.style.ERROR(str(error)))
                if isinstance(model_name, str):
                    invalid_models.add(model_name)
                continue

            schedule = (retirement_date, provider or "")
            if model_name in schedules and schedules[model_name] != schedule:
                invalid_models.add(model_name)
                failed += 1
                self.stderr.write(
                    self.style.ERROR(f"Conflicting deprecation entries for {model_name}")
                )
            else:
                schedules[model_name] = schedule

        catalogue_by_name = defaultdict(list)
        for item in catalogue:
            if not isinstance(item, dict) or not isinstance(item.get("model_name"), str):
                raise CommandError("Invalid model catalogue response")
            catalogue_by_name[item["model_name"]].append(item)

        affected = defaultdict(dict)
        for key in Key.objects.select_related("project").order_by("pk"):
            if not isinstance(key.models, list) or not all(
                isinstance(identifier, str) for identifier in key.models
            ):
                failed += 1
                self.stderr.write(self.style.ERROR(f"Invalid model snapshot for key {key.pk}"))
                continue
            for model_name in set(key.models) & schedules.keys():
                if model_name not in invalid_models:
                    affected[model_name][key.project_id] = key.project

        for model_name, projects in affected.items():
            retirement_date, feed_provider = schedules[model_name]
            names = set()
            providers = set()
            invalid_metadata = False
            for item in catalogue_by_name[model_name]:
                params = item.get("litellm_params", {})
                if not isinstance(params, dict):
                    invalid_metadata = True
                    break
                name = params.get("ai_model_name")
                provider = params.get("ai_model_provider")
                if (name and not isinstance(name, str)) or (
                    provider and not isinstance(provider, str)
                ):
                    invalid_metadata = True
                    break
                if name:
                    names.add(name)
                if provider:
                    providers.add(provider)
            if (
                invalid_metadata
                or len(names) > 1
                or len(providers) > 1
                or (not providers and not feed_provider)
            ):
                failed += 1
                self.stderr.write(
                    self.style.ERROR(f"Missing or conflicting model metadata for {model_name}")
                )
                continue
            model = ModelDeprecation(
                identifier=model_name,
                name=next(iter(names), model_name),
                provider=next(iter(providers), feed_provider),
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
