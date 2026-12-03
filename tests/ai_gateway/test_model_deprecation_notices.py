from io import StringIO
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone
from freezegun import freeze_time
from model_bakery import baker

from ai_gateway.exceptions import AIGatewayTransportError
from ai_gateway.models import ModelDeprecationNotification
from data_platform_app.services import GovUKNotificationError


@pytest.fixture
def deprecation_services(settings):
    settings.NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID = "deprecation-template"
    gateway = Mock()
    gateway.list_model_deprecations.return_value = [
        {
            "model_name": "gpt-4",
            "deprecation_date": "2026-12-01",
            "litellm_provider": None,
        }
    ]
    gateway.list_models_v1_info.return_value = [
        {
            "model_name": "gpt-4",
            "litellm_params": {"ai_model_name": "GPT-4", "ai_model_provider": "OpenAI"},
        }
    ]
    notify = Mock()
    notify.send_email.return_value = UUID("11111111-1111-1111-1111-111111111111")
    with (
        patch(
            "ai_gateway.management.commands.send_model_deprecation_notices."
            "AIGatewayClient.from_settings",
            return_value=gateway,
        ),
        patch(
            "ai_gateway.management.commands.send_model_deprecation_notices."
            "GovUKNotificationsService.from_settings",
            return_value=notify,
        ),
    ):
        yield gateway, notify


@freeze_time("2026-10-28")
class TestModelDeprecationNotices:
    def test_sends_linked_keys_to_active_members_once(
        self, project, project_member, key, deprecation_services
    ):
        gateway, notify = deprecation_services
        key.name = "primary [production]"
        key.save()
        another_key = baker.make(
            "ai_gateway.Key",
            project=project,
            name="secondary",
            litellm_alias="another-key",
            litellm_secret="test-secret",
            models=["gpt-4"],
        )
        baker.make(
            "ai_gateway.Key",
            project=project,
            litellm_alias="other",
            litellm_secret="test-secret",
            models=["other"],
        )
        inactive = baker.make("users.User", email="inactive@example.com", is_active=False)
        baker.make("projects.ProjectMembership", project=project, user=inactive)

        call_command("send_model_deprecation_notices")
        call_command("send_model_deprecation_notices")

        assert notify.send_email.call_count == 2
        calls = notify.send_email.call_args_list
        assert {call.kwargs["email_address"] for call in calls} == {
            project.owner.email,
            project_member.email,
        }
        personalisation = calls[0].kwargs["personalisation"]
        base = "https://test.data-platform.service.justice.gov.uk"
        assert personalisation == {
            "model_name": "GPT-4",
            "model-ID": "gpt-4",
            "provider_name": "OpenAI",
            "date": "1 December 2026",
            "project_name": project.name,
            "project_url": f"{base}/app/projects/{project.uuid}/",
            "api_keys": (
                f"* [primary \\[production\\]]({base}/app/projects/{project.uuid}/"
                f"ai-gateway/keys/{key.pk}/)\n"
                f"* [secondary]({base}/app/projects/{project.uuid}/"
                f"ai-gateway/keys/{another_key.pk}/)"
            ),
        }
        assert all(call.kwargs["template_id"] == "deprecation-template" for call in calls)
        assert ModelDeprecationNotification.objects.filter(sent_at=timezone.now()).count() == 2
        assert gateway.close.call_count == 2

    def test_new_member_and_project_get_notices_but_changes_do_not_resend(
        self, project, key, deprecation_services
    ):
        gateway, notify = deprecation_services
        call_command("send_model_deprecation_notices")

        member = baker.make("users.User", email="new@example.com")
        baker.make("projects.ProjectMembership", project=project, user=member)
        other_project = baker.make("projects.Project")
        other_member = baker.make("users.User", email="other@example.com")
        baker.make("projects.ProjectMembership", project=other_project, user=other_member)
        baker.make(
            "ai_gateway.Key",
            project=other_project,
            litellm_alias="other",
            litellm_secret="test-secret",
            models=["gpt-4"],
        )
        gateway.list_model_deprecations.return_value[0]["deprecation_date"] = "2027-01-03"
        baker.make(
            "ai_gateway.Key",
            project=project,
            litellm_alias="new-key",
            litellm_secret="test-secret",
            models=["gpt-4"],
        )

        call_command("send_model_deprecation_notices")

        assert notify.send_email.call_count == 3
        assert {call.kwargs["email_address"] for call in notify.send_email.call_args_list} == {
            project.owner.email,
            member.email,
            other_member.email,
        }
        assert notify.send_email.call_args_list[1].kwargs["personalisation"]["date"] == (
            "3 January 2027"
        )

    def test_retries_only_failed_recipient_and_rechecks_membership(
        self, project, project_member, key, deprecation_services
    ):
        _, notify = deprecation_services
        notify.send_email.side_effect = [
            GovUKNotificationError("Notify unavailable"),
            UUID("11111111-1111-1111-1111-111111111111"),
        ]
        with (
            patch(
                "ai_gateway.management.commands.send_model_deprecation_notices."
                "sentry_sdk.capture_exception"
            ),
            pytest.raises(CommandError, match="Failed 1"),
        ):
            call_command("send_model_deprecation_notices")

        assert ModelDeprecationNotification.objects.filter(sent_at__isnull=True).count() == 1
        assert ModelDeprecationNotification.objects.filter(sent_at__isnull=False).count() == 1
        notify.send_email.side_effect = None
        call_command("send_model_deprecation_notices")
        assert notify.send_email.call_count == 3
        assert not ModelDeprecationNotification.objects.filter(sent_at__isnull=True).exists()

    def test_pending_notice_is_not_sent_after_key_or_membership_removed(
        self, project, key, deprecation_services
    ):
        _, notify = deprecation_services
        notify.send_email.side_effect = GovUKNotificationError("Notify unavailable")
        with (
            patch(
                "ai_gateway.management.commands.send_model_deprecation_notices."
                "sentry_sdk.capture_exception"
            ),
            pytest.raises(CommandError),
        ):
            call_command("send_model_deprecation_notices")
        notify.send_email.side_effect = None
        key.models = ["other"]
        key.save()
        call_command("send_model_deprecation_notices")
        assert notify.send_email.call_count == 1

        key.models = ["gpt-4"]
        key.save()
        project.memberships.all().delete()
        call_command("send_model_deprecation_notices")
        assert notify.send_email.call_count == 1

    def test_missing_provider_is_reported_without_sending(self, key, deprecation_services):
        gateway, notify = deprecation_services
        gateway.list_models_v1_info.return_value = []
        with pytest.raises(CommandError, match="Failed 1"):
            call_command("send_model_deprecation_notices")
        notify.send_email.assert_not_called()

    def test_bad_catalogue_metadata_does_not_block_another_model(
        self, project, key, deprecation_services
    ):
        gateway, notify = deprecation_services
        gateway.list_model_deprecations.return_value.append(
            {"model_name": "bad", "deprecation_date": "2026-01-01", "litellm_provider": "Example"}
        )
        gateway.list_models_v1_info.return_value.append(
            {"model_name": "bad", "litellm_params": "invalid"}
        )
        key.models.append("bad")
        key.save()

        with pytest.raises(CommandError, match="Failed 1"):
            call_command("send_model_deprecation_notices")

        notify.send_email.assert_called_once()
        assert notify.send_email.call_args.kwargs["personalisation"]["model-ID"] == "gpt-4"

    def test_sent_member_is_not_resent_after_rejoining_or_losing_email(
        self, project, key, deprecation_services
    ):
        _, notify = deprecation_services
        call_command("send_model_deprecation_notices")
        project.memberships.filter(user=project.owner).delete()
        call_command("send_model_deprecation_notices")
        baker.make("projects.ProjectMembership", project=project, user=project.owner)
        project.owner.email = ""
        project.owner.save()
        call_command("send_model_deprecation_notices")
        notify.send_email.assert_called_once()

    def test_uses_feed_provider_when_catalogue_does_not_contain_model(
        self, project, key, deprecation_services
    ):
        gateway, notify = deprecation_services
        gateway.list_model_deprecations.return_value[0]["litellm_provider"] = "Example"
        gateway.list_models_v1_info.return_value = []
        call_command("send_model_deprecation_notices")
        personalisation = notify.send_email.call_args.kwargs["personalisation"]
        assert personalisation["provider_name"] == "Example"
        assert personalisation["model_name"] == "gpt-4"

    def test_invalid_entry_does_not_block_independent_model(
        self, project, key, deprecation_services
    ):
        gateway, notify = deprecation_services
        gateway.list_model_deprecations.return_value.append(
            {"model_name": "bad", "deprecation_date": "not-a-date"}
        )
        with pytest.raises(CommandError, match="Failed 1"):
            call_command("send_model_deprecation_notices")
        notify.send_email.assert_called_once()

    def test_conflicting_dates_do_not_send(self, key, deprecation_services):
        gateway, notify = deprecation_services
        gateway.list_model_deprecations.return_value.append(
            {"model_name": "gpt-4", "deprecation_date": "2027-01-01", "litellm_provider": None}
        )
        with pytest.raises(CommandError, match="Failed 1"):
            call_command("send_model_deprecation_notices")
        notify.send_email.assert_not_called()

    def test_missing_email_is_reported(self, project, key, deprecation_services):
        _, notify = deprecation_services
        project.owner.email = ""
        project.owner.save()
        errors = StringIO()
        with pytest.raises(CommandError, match="Failed 1"):
            call_command("send_model_deprecation_notices", stderr=errors)
        assert "Missing or invalid email" in errors.getvalue()
        notify.send_email.assert_not_called()

    def test_gateway_failure_closes_client(self, deprecation_services):
        gateway, notify = deprecation_services
        gateway.list_model_deprecations.side_effect = AIGatewayTransportError("unavailable")
        with pytest.raises(CommandError, match="Failed to retrieve"):
            call_command("send_model_deprecation_notices")
        gateway.close.assert_called_once()
        notify.send_email.assert_not_called()

    def test_missing_template_is_explicit(self, settings, key, deprecation_services):
        _, notify = deprecation_services
        settings.NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID = ""
        with pytest.raises(CommandError, match="NOTIFY_MODEL_DEPRECATION_TEMPLATE_ID"):
            call_command("send_model_deprecation_notices")
        notify.send_email.assert_not_called()
