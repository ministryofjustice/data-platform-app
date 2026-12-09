from typing import Self

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.functional import cached_property
from django_extensions.db.models import TimeStampedModel
from simple_history.models import HistoricalRecords

from ai_gateway.fields import EncryptedTextField


class Team(TimeStampedModel):
    project = models.OneToOneField(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="ai_gateway_team",
    )
    litellm_team_id = models.CharField(max_length=255, unique=True)
    history = HistoricalRecords(table_name="ai_gateway_team_history")

    class Meta:
        db_table = "ai_gateway_team"

    def __str__(self) -> str:
        return f"AI Gateway team for {self.project.name}"


class BudgetAlert(TimeStampedModel):
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="budget_alerts",
    )
    period_start = models.DateField()
    threshold_percent = models.PositiveSmallIntegerField()
    spend = models.DecimalField(max_digits=18, decimal_places=6)
    budget = models.DecimalField(max_digits=18, decimal_places=6)

    class Meta:
        db_table = "ai_gateway_budget_alert"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "period_start", "budget", "threshold_percent"],
                name="budget_alert_project_month_budget_threshold_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(threshold_percent__gte=1, threshold_percent__lte=100),
                name="budget_alert_threshold_range",
            ),
            models.CheckConstraint(
                condition=models.Q(period_start__day=1),
                name="budget_alert_month_start",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.project.name}: {self.threshold_percent}% ({self.period_start:%Y-%m})"


class BudgetAlertNotificationQuerySet(models.QuerySet):
    def pending(self) -> Self:
        """Return current-month unsent warnings."""
        return self.filter(
            sent_at__isnull=True,
            alert__period_start=timezone.localdate().replace(day=1),
        )


class BudgetAlertNotification(TimeStampedModel):
    objects = BudgetAlertNotificationQuerySet.as_manager()

    alert = models.ForeignKey(
        BudgetAlert,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="budget_alert_notifications",
    )
    email_address = models.EmailField()
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When GOV.UK Notify accepted the email, not when it was delivered.",
    )
    notify_notification_id = models.UUIDField(null=True, blank=True)

    class Meta:
        db_table = "ai_gateway_budget_alert_notification"
        constraints = [
            models.UniqueConstraint(
                fields=["alert", "email_address"],
                name="budget_alert_notification_email_uniq",
            )
        ]

    def __str__(self) -> str:
        return f"Budget alert {self.alert_id}: {self.email_address}"


class ModelDeprecationNotification(TimeStampedModel):
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="model_deprecation_notifications",
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="model_deprecation_notifications",
    )
    model_identifier = models.CharField(max_length=512)
    email_address = models.EmailField()
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When GOV.UK Notify accepted the email, not when it was delivered.",
    )
    notify_notification_id = models.UUIDField(null=True, blank=True)

    class Meta:
        db_table = "ai_gateway_model_deprecation_notification"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "recipient", "model_identifier"],
                name="model_deprecation_project_recipient_model_uniq",
            )
        ]

    def __str__(self) -> str:
        return f"{self.project}: {self.model_identifier} for {self.recipient}"


class KeyHistoricalModel(models.Model):
    class Meta:
        abstract = True

    def _changes(self, source: list[str], comparison: list[str]) -> list:
        """Return sorted items present in source but not comparison."""
        changes = list(set(source) - set(comparison))
        changes.sort()
        return changes

    @cached_property
    def previous_record(self):
        return self.prev_record

    @cached_property
    def models_added(self) -> list:
        if self.history_type == "+":
            return self.models

        if not self.previous_record:
            return []
        return self._changes(source=self.models, comparison=self.previous_record.models)

    @cached_property
    def models_removed(self) -> list:
        if not self.previous_record:
            return []
        return self._changes(source=self.previous_record.models, comparison=self.models)

    @property
    def has_models_added_and_removed(self) -> bool:
        return bool(self.models_added and self.models_removed)

    @cached_property
    def has_model_changes(self) -> bool:
        return bool(self.models_added or self.models_removed)

    @cached_property
    def model_change_type(self) -> str | None:
        if self.history_type == "+":
            return "Key created"
        if self.has_models_added_and_removed:
            return "Models changed"
        if self.models_added:
            return "Model added" if len(self.models_added) == 1 else "Models added"
        if self.models_removed:
            return "Model removed" if len(self.models_removed) == 1 else "Models removed"
        if self.litellm_token != self.previous_record.litellm_token:
            return "Key regenerated"
        return None


class Key(TimeStampedModel):
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="ai_gateway_keys",
    )
    name = models.CharField(max_length=255)
    litellm_secret = EncryptedTextField()
    litellm_alias = models.CharField(max_length=512, unique=True)
    litellm_token = models.CharField(max_length=255)
    masked_key = models.CharField(max_length=64)
    created_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
    )
    models = models.JSONField(
        default=list,
        help_text=(
            "Model identifiers last successfully applied by this application. "
            "Only changes made through this application are captured; "
            "the AI Gateway remains the source of truth."
        ),
    )
    history = HistoricalRecords(
        bases=(KeyHistoricalModel,),
        table_name="ai_gateway_key_history",
        excluded_fields=["litellm_secret"],
    )

    class Meta:
        db_table = "ai_gateway_key"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "name"],
                name="ai_gateway_key_project_name_uniq",
            )
        ]

    def __str__(self) -> str:
        return self.name
