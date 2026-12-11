from __future__ import annotations

from datetime import date, timedelta
from functools import cached_property
from typing import Any
from urllib.parse import urlencode

import sentry_sdk
import structlog
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.generic import DeleteView, DetailView, FormView, ListView, TemplateView, View
from django.views.generic.detail import SingleObjectMixin

from ai_gateway.exceptions import AIGatewayError
from ai_gateway.filtering import VISIBLE_LIMIT, filter_models
from ai_gateway.forms import (
    KeyCreateForm,
    KeyModelChangeForm,
    UsageDailyFilterForm,
    UsageMonthForm,
    UsagePeriodForm,
    build_model_usage_rate_formset,
)
from ai_gateway.mixins import BudgetLimitBannerMixin
from ai_gateway.models import Key, Team
from ai_gateway.services import (
    DAILY_SPEND_PREVIEW_COUNT,
    METRICS_START_DATE,
    KeyService,
    MetricsService,
    UsageService,
    estimate_costs,
)
from data_platform_app.mixins import FeatureRequiredMixin
from projects.mixins import (
    ExistingProjectMixin,
    ProjectLayoutContextMixin,
    ProjectPermissionRequiredMixin,
)
from projects.models import Project, ProjectPermission

logger = structlog.get_logger(__name__)


class AIModelAvailabilityView(TemplateView):
    """Show the live AI Gateway model catalogue and its configured availability."""

    template_name = "ai_gateway/model-availability.html"

    def get(self, request, *args, **kwargs):
        context = self.get_context_data(**kwargs)
        if request.htmx:
            return render(
                request,
                "ai_gateway/partials/model-availability-results.html",
                context,
            )
        return self.render_to_response(context)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = self.request.GET.get("search", "")
        provider = self.request.GET.get("provider", "")
        region = self.request.GET.get("region", "")

        try:
            with KeyService.from_settings() as service:
                all_models = service.list_public_models()
        except AIGatewayError as error:
            sentry_sdk.capture_exception(error)
            all_models = []
            context["model_catalogue_error"] = (
                "Model availability is temporarily unavailable. Please try again later."
            )

        context.update(
            {
                "models": filter_models(
                    all_models,
                    search=search,
                    provider=provider,
                    region=region,
                ),
                "model_providers": sorted(
                    {model["provider"] for model in all_models if model.get("provider")}
                ),
                "model_regions": sorted({model["region"] for model in all_models}),
                "filter_search": search,
                "filter_provider": provider,
                "filter_region": region,
            }
        )
        return context


class MetricsDashboardView(PermissionRequiredMixin, TemplateView):
    """Show service adoption and AI Gateway metrics to superusers."""

    template_name = "ai_gateway/metrics.html"
    permission_required = "users.view_metrics"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            with MetricsService.from_settings() as service:
                metrics = service.get_metrics()
        except AIGatewayError as error:
            sentry_sdk.capture_exception(error)
            context["metrics_error"] = (
                "AI Gateway usage metrics are temporarily unavailable. Please try again later."
            )
            return context

        adoption = metrics["adoption"]
        usage = metrics["usage"]
        reporting_date = date.fromisoformat(usage["period"]["end_date"])
        default_start_date = max(METRICS_START_DATE, reporting_date - timedelta(days=29))
        context.update(
            {
                "metrics_start_date": METRICS_START_DATE,
                "summary_metrics": [
                    {"label": "Users", "value": adoption["totals"]["users"]},
                    {"label": "Projects", "value": adoption["totals"]["projects"]},
                    {"label": "Keys", "value": adoption["totals"]["keys"]},
                    {"label": "Requests", "value": usage["totals"]["requests"]},
                    {"label": "Tokens", "value": usage["totals"]["tokens"]},
                    {
                        "label": "AI Gateway spend",
                        "value": usage["totals"]["spend"],
                        "is_currency": True,
                    },
                ],
                "adoption_charts": [
                    self._adoption_chart(adoption["daily"], default_start_date, "users"),
                    self._adoption_chart(adoption["daily"], default_start_date, "projects"),
                ],
                "usage_charts": [
                    self._single_metric_chart(
                        name="daily-spend",
                        title="Spend",
                        rows=usage["daily"],
                        label_key="date",
                        value_key="spend",
                        chart_type="line",
                        default_start_date=default_start_date,
                    ),
                    self._single_metric_chart(
                        name="Requests",
                        title="Daily AI Gateway requests",
                        rows=usage["daily"],
                        label_key="date",
                        value_key="requests",
                        chart_type="line",
                        default_start_date=default_start_date,
                    ),
                ],
                "business_unit_charts": [
                    self._single_metric_chart(
                        name="business-unit-spend",
                        title="Spend by business unit",
                        rows=usage["by_business_unit"],
                        label_key="business_unit",
                        value_key="spend",
                        horizontal=True,
                    ),
                    self._single_metric_chart(
                        name="business-unit-projects",
                        title="Projects by business unit",
                        rows=adoption["projects_by_business_unit"],
                        label_key="business_unit",
                        value_key="projects",
                        horizontal=True,
                    ),
                    self._single_metric_chart(
                        name="business-unit-requests",
                        title="Requests by business unit",
                        rows=usage["by_business_unit"],
                        label_key="business_unit",
                        value_key="requests",
                        horizontal=True,
                    ),
                    self._single_metric_chart(
                        name="business-unit-tokens",
                        title="Tokens by business unit",
                        rows=usage["by_business_unit"],
                        label_key="business_unit",
                        value_key="tokens",
                        horizontal=True,
                    ),
                ],
                "model_charts": [
                    self._single_metric_chart(
                        name="model-spend",
                        title="Spend by model",
                        rows=usage["by_model"],
                        label_key="model",
                        value_key="spend",
                        horizontal=True,
                    ),
                    self._single_metric_chart(
                        name="model-family-spend",
                        title="Spend by model family",
                        rows=usage["by_model_family"],
                        label_key="family",
                        value_key="spend",
                        horizontal=True,
                    ),
                ],
            }
        )
        return context

    @staticmethod
    def _adoption_chart(
        rows: list[dict[str, Any]], default_start_date: date, metric: str
    ) -> dict[str, Any]:
        new_key = f"new_{metric}"
        total_key = f"total_{metric}"
        colour = "#1d70b8" if metric == "users" else "#4b9b7d"
        return {
            "name": f"daily-{metric}",
            "title": f"New and total {metric}",
            "accessible_label": f"Daily new and cumulative {metric}",
            "has_data": bool(rows),
            "data": {
                "labels": [row["date"] for row in rows],
                "series": [
                    {
                        "name": f"New {metric}",
                        "values": [row[new_key] for row in rows],
                        "y_axis_index": 0,
                        "line_style": "solid",
                        "color": colour,
                    },
                    {
                        "name": f"Total {metric}",
                        "values": [row[total_key] for row in rows],
                        "y_axis_index": 1,
                        "line_style": "dashed",
                        "color": colour,
                    },
                ],
                "category_axis_label": "Date",
                "value_axis_label": f"New {metric}",
                "secondary_value_axis_label": "Cumulative total",
                "value_format": "count",
                "chart_type": "line",
                "data_zoom": {"start": default_start_date.isoformat()},
            },
        }

    @staticmethod
    def _single_metric_chart(
        *,
        name: str,
        title: str,
        rows: list[dict[str, Any]],
        label_key: str,
        value_key: str,
        chart_type: str = "bar",
        horizontal: bool = False,
        default_start_date: date | None = None,
    ) -> dict[str, Any]:
        chart_rows = rows
        if label_key == "model":
            chart_rows = [row for row in rows if row["requests"] or row["tokens"] or row["spend"]]
            chart_rows = chart_rows[:10]
        if horizontal:
            chart_rows = list(reversed(chart_rows))
        category_axis_label = {
            "date": "Date",
            "business_unit": "Business unit",
            "model": "Model",
            "family": "Model family",
        }[label_key]
        value_axis_label = {
            "spend": "Spend (USD)",
            "requests": "Requests",
            "projects": "Projects",
            "tokens": "Tokens",
        }[value_key]
        chart_data = {
            "labels": [row[label_key] for row in chart_rows],
            "values": [row[value_key] for row in chart_rows],
            "category_axis_label": category_axis_label,
            "value_axis_label": value_axis_label,
            "value_format": "currency" if value_key == "spend" else "count",
            "chart_type": chart_type,
        }
        if horizontal:
            chart_data["horizontal"] = True
        if default_start_date:
            chart_data["data_zoom"] = {"start": default_start_date.isoformat()}

        chart = {
            "name": name,
            "title": title,
            "accessible_label": title,
            "has_data": bool(rows),
            "data": chart_data,
        }
        if horizontal:
            if label_key == "model":
                chart["table_rows"] = [(row["model"], row["spend"], row["family"]) for row in rows]
            else:
                chart["table_rows"] = [(row[label_key], row[value_key]) for row in chart_rows]
        return chart


class AICostUsageCalculatorView(TemplateView):
    """Estimate AI Gateway usage costs across providers and models."""

    template_name = "ai_gateway/ai_cost_usage_calculator.html"

    @cached_property
    def available_models(self) -> list[dict[str, Any]]:
        with KeyService.from_settings() as service:
            return service.list_public_models()

    def get(self, request, *args, **kwargs):
        if not request.htmx:
            return super().get(request, *args, **kwargs)

        provider = request.GET.get("provider")
        models = filter_models(self.available_models, provider=provider)
        return render(
            request,
            "ai_gateway/partials/model_list.html",
            {"models": models},
        )

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        usage_period_form = UsagePeriodForm(request.POST)
        formset = build_model_usage_rate_formset(
            available_models=self.available_models, data=request.POST
        )

        context = self.get_context_data(usage_period_form=usage_period_form, formset=formset)

        if usage_period_form.is_valid() and formset.is_valid():
            context["estimate_result"] = estimate_costs(
                usage_period=usage_period_form.cleaned_data["usage_period"],
                model_rows=[row for row in formset.cleaned_data if row],
                available_models=self.available_models,
            )

        return self.render_to_response(context)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.setdefault("usage_period_form", UsagePeriodForm())
        context.setdefault(
            "formset",
            build_model_usage_rate_formset(available_models=self.available_models),
        )
        formset = context["formset"]
        context["error_summary_items"] = self._error_summary_items(
            context["usage_period_form"], formset
        )
        context["formset_has_errors"] = bool(formset.non_form_errors()) or any(
            form.errors for form in formset
        )
        return context

    def _error_summary_items(self, usage_period_form, formset) -> list[dict[str, str]]:
        """Flatten every field/non-field error into deduplicated GOV.UK error summary items."""
        items = [
            {"href": f"#{field.id_for_label}", "message": error}
            for field in usage_period_form
            for error in field.errors
        ]
        items += [
            {"href": "#models-usage-rates", "message": error}
            for error in formset.non_form_errors()
        ]
        items += [
            {"href": "#models-usage-rates", "message": error}
            for form in formset
            for error in form.non_field_errors()
        ]
        items += [
            {"href": f"#{field.id_for_label}", "message": error}
            for form in formset
            for field in form
            for error in field.errors
        ]

        seen_messages: set[str] = set()
        deduplicated_items = []
        for item in items:
            if item["message"] in seen_messages:
                continue
            seen_messages.add(item["message"])
            deduplicated_items.append(item)
        return deduplicated_items


class UsageView(
    BudgetLimitBannerMixin,
    FeatureRequiredMixin,
    ExistingProjectMixin,
    ProjectLayoutContextMixin,
    TemplateView,
):
    """
    The usage UI is a single page with GOV.UK tabs for Overview, Spend per API key and
    Spend per model.
    """

    template_name = "ai_gateway/usage.html"
    feature_flag = "AI_GATEWAY_COSTS"
    active_project_section = "ai_gateway"
    active_ai_gateway_section = "usage"
    budget_limit_banner_auto = False

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        context = self.get_context_data(**kwargs)
        overview_data = context.get("overview_data", {})
        # Check if a key has existed against the project at any point
        context["has_keys"] = Key.history.filter(project_id=self.project.pk).exists()
        if request.htmx and request.GET.get("daily") == "all" and overview_data.get("has_usage"):
            return render(
                request,
                "includes/ai_gateway/_usage_spend_table.html",
                {
                    "column_label": "Date",
                    "rows": overview_data["daily_spend_preview"],
                    "show_all": overview_data["daily_show_all"],
                },
            )
        if request.htmx:
            for param, dimension in (("key_daily", "key_data"), ("model_daily", "model_data")):
                daily = context[dimension].get("daily", {})
                if request.GET.get(param) == "all" and daily.get("expanded"):
                    return render(
                        request,
                        "includes/ai_gateway/_usage_spend_table.html",
                        {
                            "column_label": "Date",
                            "rows": daily["rows"],
                            "show_tokens": dimension == "model_data",
                        },
                    )
        return self.render_to_response(context)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            ai_gateway_team = self.project.ai_gateway_team
        except Team.DoesNotExist:
            empty = {"has_usage": False}
            context.update(
                {
                    "overview_data": empty,
                    "key_data": empty,
                    "model_data": empty,
                    "show_budget_limit_banner": False,
                }
            )
            return context

        try:
            context.update(self._get_usage_context(ai_gateway_team))
        except AIGatewayError as error:
            sentry_sdk.capture_exception(error)
            error_message = (
                'If this problem persists, you can <a class="govuk-link" '
                'href="https://moj.enterprise.slack.com/archives/C0B949G0J2X">raise an issue in '
                "the #ask-data-platform Slack channel</a>. Include your Project ID and Key ID ("
                "not your API key) in the message."
            )
            context["usage_error"] = error_message
            return context

        overview_data = context["overview_data"]
        if overview_data["has_usage"] and self.request.GET.get("daily") == "all":
            overview_data["daily_spend_preview"] = overview_data["daily_spend"]
            # Expanded view shows every day, so drop the "Showing X of Y" truncation note.
            overview_data["daily_show_all"] = None

        return context

    def _get_usage_context(self, team: Team) -> dict[str, Any]:
        with UsageService.from_settings(team=team) as service:
            month_choices = service.get_usage_month_choices()
            month_form = UsageMonthForm(
                self.request.GET or None,
                month_choices=month_choices,
            )

            selected_month = month_choices[0]
            if month_form.is_valid() and month_form.cleaned_data["month"]:
                selected_month = month_form.cleaned_data["month"]

            selections = {
                "key_alias": self.request.GET.get("key", ""),
                "model_name": self.request.GET.get("model", ""),
            }
            usage = (
                service.get_usage(selected_month, **selections)
                if any(selections.values())
                else service.get_usage(selected_month)
            )
            key_daily = usage["key_data"].get("daily", {})
            model_daily = usage["model_data"].get("daily", {})
            filters = {
                "key": key_daily.get("selected", ""),
                "model": model_daily.get("selected", ""),
                "daily": "all" if self.request.GET.get("daily") == "all" else "",
                "key_daily": "",
                "model_daily": "",
            }
            daily_sections = (
                ("key_daily", key_daily, "spend-per-key"),
                ("model_daily", model_daily, "spend-per-model"),
            )
            for param, daily, tab_id in daily_sections:
                rows = daily.get("rows", [])
                expanded = (
                    self.request.GET.get(param) == "all"
                    and bool(daily.get("selected"))
                    and len(rows) > DAILY_SPEND_PREVIEW_COUNT
                )
                filters[param] = "all" if expanded else ""
                daily["expanded"] = expanded
                daily["table_rows"] = rows if expanded else rows[:DAILY_SPEND_PREVIEW_COUNT]
                show_all = None
                if len(rows) > DAILY_SPEND_PREVIEW_COUNT and daily.get("selected"):
                    query = {name: value for name, value in filters.items() if value}
                    query.update(
                        {
                            "month": selected_month.strftime("%Y-%m"),
                            param: "all",
                        }
                    )
                    show_all = {
                        "shown": DAILY_SPEND_PREVIEW_COUNT,
                        "total": len(rows),
                        "url": f"?{urlencode(query)}#{tab_id}",
                    }
                daily["show_all"] = None if expanded else show_all

            daily_filter_form = UsageDailyFilterForm(
                key_choices=key_daily.get("choices", []),
                model_choices=model_daily.get("choices", []),
                initial={"key": filters["key"], "model": filters["model"]},
                auto_id="id_usage_%s",
            )
            show_all = usage["overview_data"].get("daily_show_all")
            if show_all:
                query = {name: value for name, value in filters.items() if value}
                query.update({"month": selected_month.strftime("%Y-%m"), "daily": "all"})
                show_all["url"] = f"?{urlencode(query)}"

            show_budget_limit = self.get_budget_limit_banner(
                team=team, service=service, month=selected_month
            )

            return {
                "month_form": month_form,
                "selected_month": selected_month,
                "daily_filter_form": daily_filter_form,
                "usage_filters": filters,
                "usage_url": reverse("ai_gateway:usage", args=[self.project.uuid]),
                "show_budget_limit_banner": show_budget_limit,
                **usage,
            }


class KeyListView(
    BudgetLimitBannerMixin, ExistingProjectMixin, ProjectLayoutContextMixin, ListView
):
    template_name = "ai_gateway/key-list.html"
    context_object_name = "keys"
    active_project_section = "ai_gateway"
    active_ai_gateway_section = "keys"

    def get_queryset(self):
        return self.project.ai_gateway_keys.order_by("-created")


class AvailableModelsMixin:
    """Shared access to the models offered by the AI gateway."""

    project: Project

    @cached_property
    def available_models(self) -> list[dict[str, Any]]:
        with KeyService.from_settings() as service:
            return service.list_available_models(self.project)

    @cached_property
    def model_providers(self) -> list[str]:
        providers = {
            model.get("provider") for model in self.available_models if model.get("provider")
        }
        return sorted(providers)

    @cached_property
    def model_families(self) -> list[str]:
        families = {model.get("family") for model in self.available_models if model.get("family")}
        return sorted(families)

    @cached_property
    def available_models_by_name(self) -> dict[str, dict[str, Any]]:
        """
        Return a mapping of model_name to model dict for the available models for easier lookup.
        """
        return {model["model_name"]: model for model in self.available_models}

    def _model_display_names(self, model_ids: list[str]) -> list[str]:
        return [
            self.available_models_by_name[model_id]["display_name"]
            for model_id in model_ids
            if model_id in self.available_models_by_name
        ]


class ModelSelectionContextMixin(AvailableModelsMixin):
    """Builds shared context for model-selection tables with filtering and paging."""

    model_filter_url_name = "ai_gateway:key_create"

    def _model_filter_url(self, kwargs: dict[str, Any] | None = None) -> str:
        """Return the model-filter endpoint URL for the current view context."""
        return reverse(self.model_filter_url_name, kwargs=kwargs or dict(self.kwargs))

    def _selected_model_ids(self, params) -> list[str]:
        return params.getlist("models")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self._model_list_context())
        return context

    def _valid_selected_model_ids(self, params) -> list[str]:
        return [
            model_id
            for model_id in self._selected_model_ids(params)
            if model_id in self.available_models_by_name
        ]

    def _pinned_models(
        self,
        selected_model_ids: list[str],
        matches: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Selected models excluded by the active filters, shown above the table in full."""
        matching_model_ids = {model["model_name"] for model in matches}

        return [
            self.available_models_by_name[model_id]
            for model_id in selected_model_ids
            if model_id not in matching_model_ids
        ]

    def _hidden_selected_models(
        self,
        selected_model_ids: list[str],
        visible_models: list[dict[str, Any]],
    ) -> list[str]:

        if not selected_model_ids:
            return []

        visible_model_ids = {model["model_name"] for model in visible_models}
        return [
            model["model_name"]
            for model in self.available_models
            if model["model_name"] in selected_model_ids
            and model["model_name"] not in visible_model_ids
        ]

    def _model_list_context(self) -> dict[str, Any]:
        """Build the filtered, paged model-selection context.

        Selected models are derived from request parameters and preserved across filtering and
        collapsing/expanding without session state.
        """
        params = self.request.POST if self.request.method == "POST" else self.request.GET
        search = params.get("search", "")
        provider = params.get("provider", "")
        family = params.get("family", "")
        expanded = params.get("expanded") == "1"
        selected_model_ids = self._valid_selected_model_ids(params)

        filtered_models = filter_models(
            self.available_models,
            search=search,
            provider=provider,
            family=family,
            selected_model_ids=selected_model_ids,
        )
        pinned_models = self._pinned_models(selected_model_ids, filtered_models)
        visible_matches = filtered_models if expanded else filtered_models[:VISIBLE_LIMIT]
        # Pinned models don't count toward the visible limit.
        visible_models = [*pinned_models, *visible_matches]

        if not self.available_models:
            logger.warning("no_available_models_returned_by_ai_gateway")
            sentry_sdk.capture_message("No available models returned by AI Gateway.")

        hidden_selected_models = self._hidden_selected_models(selected_model_ids, visible_models)

        return {
            "model_filter_url_name": self.model_filter_url_name,
            "model_filter_url": self._model_filter_url(),
            "model_providers": self.model_providers,
            "model_families": self.model_families,
            "visible_models": visible_models,
            "hidden_selected_models": hidden_selected_models,
            "selected_models": selected_model_ids,
            "filter_search": search,
            "filter_provider": provider,
            "filter_family": family,
            "expanded": expanded,
            "match_count": len(filtered_models),
            "visible_count": len(visible_matches),
            "has_pinned_models": bool(pinned_models),
            "has_more": len(filtered_models) > len(visible_matches),
        }


class KeyCreateView(
    ProjectPermissionRequiredMixin, ExistingProjectMixin, ModelSelectionContextMixin, FormView
):
    """Collects a key name and model selection, then hands off to the confirmation step."""

    permission_required = ProjectPermission.MANAGE_API_KEYS.permission_name
    template_name = "ai_gateway/key-create.html"
    form_class = KeyCreateForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["project"] = self.project
        kwargs["available_models"] = self.available_models
        if self.request.method == "GET" and self.request.GET.get("show_errors") == "1":
            kwargs["data"] = self.request.GET
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        initial["name"] = self.request.GET.get("name", "")
        return initial

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if request.htmx:
            context = {"project": self.project, **self._model_list_context()}
            return render(request, "includes/ai_gateway/_model_list.html", context)
        return super().get(request, *args, **kwargs)

    def form_valid(self, form: KeyCreateForm) -> HttpResponse:
        query = urlencode(
            {"name": form.cleaned_data["name"], "models": form.cleaned_data["models"]},
            doseq=True,
        )
        url = reverse("ai_gateway:key_create_confirm", kwargs={"uuid": self.project.uuid})
        return redirect(f"{url}?{query}")


class KeyCreateConfirmView(
    ProjectPermissionRequiredMixin, ExistingProjectMixin, AvailableModelsMixin, View
):
    """Reviews the submitted key details and creates the key on confirmation."""

    permission_required = ProjectPermission.MANAGE_API_KEYS.permission_name
    template_name = "ai_gateway/key-create-confirm.html"

    def _key_create_url(self, name: str, model_ids: list[str], show_errors: bool = False) -> str:
        params = {"name": name, "models": model_ids}
        if show_errors:
            params["show_errors"] = "1"
        query = urlencode(params, doseq=True)
        url = reverse("ai_gateway:key_create", kwargs={"uuid": self.project.uuid})
        return f"{url}?{query}"

    def _get_form(self, data) -> KeyCreateForm:
        return KeyCreateForm(
            data=data,
            project=self.project,
            available_models=self.available_models,
        )

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        form = self._get_form(request.GET)
        if not form.is_valid():
            return redirect(
                self._key_create_url(
                    name=request.GET.get("name", ""),
                    model_ids=request.GET.getlist("models"),
                    show_errors=True,
                )
            )

        name = form.cleaned_data["name"]
        model_ids = form.cleaned_data["models"]

        context = {
            "project": self.project,
            "key_name": name,
            "selected_model_ids": model_ids,
            "selected_model_names": self._model_display_names(model_ids),
            "change_url": self._key_create_url(name=name, model_ids=model_ids),
        }
        return render(request, self.template_name, context)

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        form = self._get_form(request.POST)
        if not form.is_valid():
            return redirect(
                self._key_create_url(
                    name=request.POST.get("name", ""),
                    model_ids=request.POST.getlist("models"),
                    show_errors=True,
                )
            )

        with KeyService.from_settings() as service:
            plaintext_key, key_pk = service.create_key(
                project=self.project,
                name=form.cleaned_data["name"],
                models=form.cleaned_data["models"],
                created_by=request.user,
            )

        response = render(
            request,
            "ai_gateway/key-created.html",
            {"project": self.project, "plaintext_key": plaintext_key, "key_pk": key_pk},
        )
        add_never_cache_headers(response)
        return response


class KeyScopedMixin(ExistingProjectMixin):
    """Resolves a key scoped to the current project."""

    @cached_property
    def key(self) -> Key:
        return get_object_or_404(self.project.ai_gateway_keys.all(), pk=self.kwargs["pk"])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if "key" not in context:
            context["key"] = self.key
        return context


class KeyModelChangeView(
    ProjectPermissionRequiredMixin, KeyScopedMixin, ModelSelectionContextMixin, FormView
):
    """Lets users amend model selection for an existing key before review."""

    permission_required = ProjectPermission.MANAGE_API_KEYS.permission_name
    template_name = "ai_gateway/key-model-change.html"
    form_class = KeyModelChangeForm
    model_filter_url_name = "ai_gateway:key_model_change"

    def _htmx_model_list_context(self) -> dict[str, Any]:
        return {
            "project": self.project,
            "key": self.key,
            **self._model_list_context(),
        }

    @cached_property
    def current_key_model_ids(self) -> list[str]:
        with KeyService.from_settings() as service:
            models = service.get_models_for_key(self.key)

        if models == [KeyService.NO_DEFAULT_MODELS]:
            return []

        return [model for model in models if model in self.available_models_by_name]

    def _selected_model_ids(self, params) -> list[str]:
        selected_models = params.getlist("models")
        if selected_models:
            return selected_models
        return self.current_key_model_ids

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["available_models"] = self.available_models
        kwargs["current_models"] = self.current_key_model_ids
        if self.request.method == "GET" and self.request.GET.get("show_errors") == "1":
            kwargs["data"] = self.request.GET
        return kwargs

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if request.htmx:
            return render(
                request,
                "includes/ai_gateway/_model_list.html",
                self._htmx_model_list_context(),
            )
        return super().get(request, *args, **kwargs)

    def form_valid(self, form: KeyModelChangeForm) -> HttpResponse:
        query = urlencode({"models": form.cleaned_data["models"]}, doseq=True)
        url = reverse(
            "ai_gateway:key_model_change_review",
            kwargs={"uuid": self.project.uuid, "pk": self.key.pk},
        )
        return redirect(f"{url}?{query}")


class KeyModelChangeConfirmView(
    ProjectPermissionRequiredMixin, KeyScopedMixin, AvailableModelsMixin, FormView
):
    """Shows a review table of model changes before applying them."""

    permission_required = ProjectPermission.MANAGE_API_KEYS.permission_name
    template_name = "ai_gateway/key-model-change-review.html"
    form_class = KeyModelChangeForm

    def _ordered_model_ids(self, model_ids: set[str]) -> list[str]:
        return [
            model["model_name"]
            for model in self.available_models
            if model["model_name"] in model_ids
        ]

    def _ordered_model_names(self, model_ids: set[str]) -> list[str]:
        return self._model_display_names(self._ordered_model_ids(model_ids))

    def _change_url(self, model_ids: list[str] | None = None) -> str:
        url = reverse(
            "ai_gateway:key_model_change",
            kwargs={"uuid": self.project.uuid, "pk": self.key.pk},
        )
        if model_ids is None:
            return url
        return f"{url}?{urlencode({'models': model_ids}, doseq=True)}"

    @cached_property
    def current_gateway_models(self) -> list[str]:
        with KeyService.from_settings() as service:
            return service.get_models_for_key(self.key)

    @cached_property
    def current_models(self) -> set[str]:
        return {
            model for model in self.current_gateway_models if model != KeyService.NO_DEFAULT_MODELS
        }

    def form_valid(self, form: KeyModelChangeForm) -> HttpResponse:
        selected_model_ids = form.cleaned_data["models"]

        try:
            with KeyService.from_settings() as service:
                service.update_models_for_key(
                    key=self.key,
                    models=selected_model_ids,
                    changed_by=self.request.user,
                )
        except AIGatewayError as error:
            sentry_sdk.capture_exception(error)
            error_message = (
                'If this problem persists, you can <a class="govuk-link" '
                'href="https://moj.enterprise.slack.com/archives/C0B949G0J2X">raise an issue in '
                "the #ask-data-platform Slack channel</a>. Include your Project ID and Key ID ("
                "not your API key) in the message."
            )
            self.request.session["error_message"] = {
                "heading": "Could not update models",
                "message": error_message,
            }
            return redirect("ai_gateway:key_detail", uuid=self.project.uuid, pk=self.key.pk)

        self.request.session["success_message"] = {
            "heading": "Models changed",
            "message": "You've updated the models for this key",
        }
        return redirect("ai_gateway:key_detail", uuid=self.project.uuid, pk=self.key.pk)

    def form_invalid(self, form):
        params = {"models": form.data.getlist("models"), "show_errors": 1}
        querystring = urlencode(params, doseq=True)
        url = self._change_url()
        return redirect(f"{url}?{querystring}")

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        form = self.get_form()
        if not form.is_valid():
            return self.form_invalid(form=form)

        context = self.get_context_data(form=form)
        return self.render_to_response(context)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = kwargs["form"]
        selected_model_ids = form.cleaned_data["models"]
        selected_model_id_set = set(selected_model_ids)
        current_models = self.current_models

        added_model_ids = selected_model_id_set - current_models
        removed_model_ids = current_models - selected_model_id_set
        retained_model_ids = current_models & selected_model_id_set
        model_change_rows = [
            {
                "label": "Added",
                "models": self._ordered_model_names(added_model_ids),
            },
            {
                "label": "Removed",
                "models": self._ordered_model_names(removed_model_ids),
            },
            {
                "label": "Retained",
                "models": self._ordered_model_names(retained_model_ids),
            },
        ]

        context.update(
            {
                "change_url": self._change_url(selected_model_ids),
                "selected_model_ids": selected_model_ids,
                "model_change_rows": model_change_rows,
            }
        )
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()

        if self.request.method == "GET":
            kwargs["data"] = self.request.GET

        kwargs.update(
            available_models=self.available_models,
            current_models=self.current_models,
        )
        return kwargs


class KeyDetailView(BudgetLimitBannerMixin, KeyScopedMixin, DetailView):
    template_name = "ai_gateway/key-detail.html"
    context_object_name = "key"

    def get_queryset(self):
        return self.project.ai_gateway_keys.all()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["success_message"] = self.request.session.pop("success_message", None)
        context["error_message"] = self.request.session.pop("error_message", None)
        with KeyService.from_settings() as service:
            try:
                models = service.get_models_for_key(self.object)
                models = [
                    "None" if model == KeyService.NO_DEFAULT_MODELS else model for model in models
                ]
                context["models"] = sorted(models, key=str.casefold)
            except AIGatewayError as error:
                sentry_sdk.capture_exception(error)
                context["models"] = []
        return context


class KeyRegenerateView(
    ProjectPermissionRequiredMixin, ExistingProjectMixin, SingleObjectMixin, TemplateView
):
    permission_required = ProjectPermission.MANAGE_API_KEYS.permission_name
    template_name = "ai_gateway/key-regenerate.html"
    context_object_name = "key"

    def get_queryset(self):
        return self.project.ai_gateway_keys.all()

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()

        try:
            with KeyService.from_settings() as service:
                plaintext_key = service.regenerate_key(key=self.object)
        except AIGatewayError as error:
            sentry_sdk.capture_exception(error)
            self.request.session["error_message"] = {
                "heading": "Could not regenerate key. Please try again later.",
            }
            return redirect("ai_gateway:key_detail", uuid=self.project.uuid, pk=self.object.pk)

        response = render(
            request,
            "ai_gateway/key-created.html",
            {
                "project": self.project,
                "plaintext_key": plaintext_key,
                "regenerated": True,
                "key_pk": self.object.pk,
            },
        )
        add_never_cache_headers(response)
        return response


class KeyRevokeView(ProjectPermissionRequiredMixin, ExistingProjectMixin, DeleteView):
    permission_required = ProjectPermission.MANAGE_API_KEYS.permission_name
    template_name = "ai_gateway/key-revoke.html"
    context_object_name = "key"
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return self.project.ai_gateway_keys.all()

    def get_success_url(self):
        return self.project.get_absolute_keys_url()

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        with KeyService.from_settings() as service:
            service.delete_key(self.object)
        self.request.session["success_message"] = {
            "heading": "Key revoked",
            "message": f"You've revoked {self.object.name}",
        }
        return HttpResponseRedirect(self.get_success_url())


class KeyHistoryView(KeyScopedMixin, ExistingProjectMixin, TemplateView):
    template_name = "ai_gateway/key-history.html"
    context_object_name = "key"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["history_records"] = self.key.history.select_related("history_user").order_by(
            "-history_date", "-history_id"
        )
        return context
