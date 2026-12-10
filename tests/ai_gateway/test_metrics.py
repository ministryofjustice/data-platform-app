import json
from datetime import date, datetime
from unittest.mock import call, create_autospec, patch

import pytest
from django.utils import timezone
from model_bakery import baker

from ai_gateway.client import AIGatewayClient
from ai_gateway.models import Team
from ai_gateway.services import (
    AdoptionMetricsService,
    MetricsService,
    MetricTotals,
    UsageMetricsService,
)
from projects.models import BusinessUnit, Project
from users.models import User


@pytest.fixture
def gateway_client():
    return create_autospec(AIGatewayClient, instance=True)


def gateway_metrics(**overrides):
    return {
        "api_requests": 4,
        "successful_requests": 3,
        "failed_requests": 1,
        "prompt_tokens": 20,
        "completion_tokens": 10,
        "total_tokens": 30,
        "spend": 1.5,
        "flat_cost": 0.0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "compression_saved_tokens": 0,
        "compression_savings_spend": 0.0,
        "prompt_caching_savings_spend": 0.0,
        "gateway_injected_caching_savings_spend": 0.0,
        "autorouter_savings_spend": 0.0,
        "total_response_time_ms": 0,
        "timed_requests": 0,
        **overrides,
    }


def gateway_activity(day, metrics, *, entities, model_groups):
    return {
        "date": day,
        "metrics": metrics,
        "breakdown": {
            "mcp_servers": {},
            "models": {},
            "providers": {},
            "endpoints": {},
            "api_keys": {},
            "entities": {
                team: {"metrics": values, "metadata": {}, "api_key_breakdown": {}}
                for team, values in entities.items()
            },
            "model_groups": {
                model: {"metrics": values, "metadata": {}, "api_key_breakdown": {}}
                for model, values in model_groups.items()
            },
        },
    }


class TestMetricTotals:
    def test_add_accumulates_multiple_calls(self):
        totals = MetricTotals()
        totals.add(gateway_metrics())
        assert totals == MetricTotals(
            requests=4,
            successful_requests=3,
            failed_requests=1,
            input_tokens=20,
            output_tokens=10,
            tokens=30,
            spend=1.5,
        )

        totals.add(gateway_metrics(spend=0.5))
        assert totals == MetricTotals(
            requests=8,
            successful_requests=6,
            failed_requests=2,
            input_tokens=40,
            output_tokens=20,
            tokens=60,
            spend=2.0,
        )


class TestMetricsService:
    def test_coordinator_delegates_with_shared_reporting_date(self, gateway_client):
        reporting_date = date(2026, 8, 2)
        adoption_response = {"adoption": "result"}
        usage_response = {"usage": "result"}
        with (
            patch(
                "ai_gateway.services.timezone.localdate", return_value=reporting_date
            ) as localdate,
            patch.object(
                AdoptionMetricsService, "get_metrics", return_value=adoption_response
            ) as adoption,
            patch.object(UsageMetricsService, "get_metrics", return_value=usage_response) as usage,
        ):
            result = MetricsService(gateway_client).get_metrics()

        assert result == {"adoption": adoption_response, "usage": usage_response}
        localdate.assert_called_once_with()
        adoption.assert_called_once_with(reporting_date)
        usage.assert_called_once_with(reporting_date)

    def test_from_settings_uses_configured_client(self, gateway_client):
        with patch.object(
            AIGatewayClient, "from_settings", return_value=gateway_client
        ) as factory:
            service = MetricsService.from_settings()

        service.close()
        factory.assert_called_once_with()
        gateway_client.close.assert_called_once_with()

    def test_context_manager_closes_client_on_success(self, gateway_client):
        with MetricsService(gateway_client) as service:
            assert isinstance(service, MetricsService)
            gateway_client.close.assert_not_called()

        gateway_client.close.assert_called_once_with()

    def test_context_manager_closes_client_when_reporting_fails(self, gateway_client):
        with (
            patch.object(AdoptionMetricsService, "get_metrics", return_value={}),
            patch.object(UsageMetricsService, "get_metrics", side_effect=ValueError("error")),
            pytest.raises(ValueError, match="error"),
            MetricsService(gateway_client) as service,
        ):
            service.get_metrics()

        gateway_client.close.assert_called_once_with()


class TestAdoptionMetricsService:
    def test_empty_adoption(self, db, settings, business_unit):
        settings.AI_GATEWAY_URL = ""
        settings.AI_GATEWAY_MASTER_KEY = ""
        zero_day = {
            "new_users": 0,
            "total_users": 0,
            "new_projects": 0,
            "total_projects": 0,
        }
        result = AdoptionMetricsService().get_metrics(date(2026, 8, 2))

        assert result["totals"] == {"users": 0, "projects": 0}
        assert result["daily"] == [
            {"date": "2026-07-31", **zero_day},
            {"date": "2026-08-01", **zero_day},
            {"date": "2026-08-02", **zero_day},
        ]
        assert {
            "business_unit": business_unit.name,
            "projects": 0,
        } in result["projects_by_business_unit"]

    def test_business_unit_without_projects_is_included(self, db):
        business_unit = baker.make(BusinessUnit)

        result = AdoptionMetricsService().get_metrics(date(2026, 8, 2))

        assert {
            "business_unit": business_unit.name,
            "projects": 0,
        } in result["projects_by_business_unit"]

    def test_reporting_date_before_start_is_rejected(self):
        with pytest.raises(ValueError) as error:
            AdoptionMetricsService().get_metrics(date(2026, 7, 30))

        assert str(error.value) == (
            "Reporting date 2026-07-30 is before the start of metrics period 2026-07-31"
        )

    def test_adoption_totals_and_daily_trends(
        self, user, non_project_user, project, business_unit, django_assert_num_queries
    ):
        operations = baker.make(BusinessUnit, name="Operations", code="OPS")
        operations_project = baker.make(Project, business_unit=operations)
        first_day = timezone.make_aware(datetime(2026, 8, 1))
        third_day = timezone.make_aware(datetime(2026, 8, 3))
        User.objects.filter(pk=user.pk).update(date_joined=first_day)
        User.objects.filter(pk=non_project_user.pk).update(date_joined=third_day)
        Project.objects.filter(pk=project.pk).update(
            created=first_day, business_unit=business_unit
        )
        Project.objects.filter(pk=operations_project.pk).update(created=third_day)

        with (
            patch("ai_gateway.services.timezone.localdate", return_value=date(2026, 8, 3)),
            django_assert_num_queries(3),
        ):
            result = AdoptionMetricsService().get_metrics()

        assert result["totals"] == {"users": 2, "projects": 2}
        assert result["daily"] == [
            {
                "date": "2026-07-31",
                "new_users": 0,
                "total_users": 0,
                "new_projects": 0,
                "total_projects": 0,
            },
            {
                "date": "2026-08-01",
                "new_users": 1,
                "total_users": 1,
                "new_projects": 1,
                "total_projects": 1,
            },
            {
                "date": "2026-08-02",
                "new_users": 0,
                "total_users": 1,
                "new_projects": 0,
                "total_projects": 1,
            },
            {
                "date": "2026-08-03",
                "new_users": 1,
                "total_users": 2,
                "new_projects": 1,
                "total_projects": 2,
            },
        ]
        assert {
            "business_unit": business_unit.name,
            "projects": 1,
        } in result["projects_by_business_unit"]
        assert {
            "business_unit": operations.name,
            "projects": 1,
        } in result["projects_by_business_unit"]

    def test_reporting_date_limits_all_adoption_metrics(
        self, user, non_project_user, project, business_unit
    ):
        later_project = baker.make(Project, business_unit=business_unit)
        before_start_date = timezone.make_aware(datetime(2026, 7, 30))
        later_date = timezone.make_aware(datetime(2026, 8, 3))
        User.objects.filter(pk=user.pk).update(date_joined=before_start_date)
        User.objects.filter(pk=non_project_user.pk).update(date_joined=later_date)
        Project.objects.filter(pk=project.pk).update(created=before_start_date)
        Project.objects.filter(pk=later_project.pk).update(created=later_date)

        result = AdoptionMetricsService().get_metrics(date(2026, 8, 1))

        assert result["totals"] == {"users": 0, "projects": 0}
        assert result["daily"] == [
            {
                "date": "2026-07-31",
                "new_users": 0,
                "total_users": 0,
                "new_projects": 0,
                "total_projects": 0,
            },
            {
                "date": "2026-08-01",
                "new_users": 0,
                "total_users": 0,
                "new_projects": 0,
                "total_projects": 0,
            },
        ]
        assert {
            "business_unit": business_unit.name,
            "projects": 0,
        } in result["projects_by_business_unit"]


class TestUsageMetricsService:
    def test_from_settings_closes_client(self, gateway_client):
        with (
            patch.object(AIGatewayClient, "from_settings", return_value=gateway_client),
            UsageMetricsService.from_settings() as service,
        ):
            assert isinstance(service, UsageMetricsService)

        gateway_client.close.assert_called_once_with()

    def test_team_queries_and_gateway_calls(
        self, team, project, business_unit, gateway_client, django_assert_num_queries
    ):
        Project.objects.filter(pk=project.pk).update(business_unit=business_unit)
        operations = baker.make(BusinessUnit, name="Operations", code="OPS")
        operations_project = baker.make(Project, business_unit=operations)
        baker.make(Team, project=operations_project, litellm_team_id="operations-team")
        gateway_client.list_models_v1_info.return_value = []
        gateway_client.team_daily_activity_aggregated.return_value = {"results": []}

        with django_assert_num_queries(1):
            result = UsageMetricsService(gateway_client).get_metrics(date(2026, 8, 2))

        gateway_client.list_models_v1_info.assert_called_once_with()
        gateway_client.team_daily_activity_aggregated.assert_called_once_with(
            team_ids=["team-xyz", "operations-team"],
            start_date="2026-07-31",
            end_date="2026-08-02",
        )
        zero = {
            "requests": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "tokens": 0,
            "spend": 0.0,
        }
        assert result["totals"] == zero
        assert len(result["by_business_unit"]) == 2
        assert {"business_unit": "Example Business Unit", **zero} in result["by_business_unit"]
        assert {"business_unit": "Operations", **zero} in result["by_business_unit"]

    def test_empty_usage_does_not_call_gateway(self, db, gateway_client):
        result = UsageMetricsService(gateway_client).get_metrics(date(2026, 8, 2))

        zero = {
            "requests": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "tokens": 0,
            "spend": 0.0,
        }
        assert result == {
            "period": {"start_date": "2026-07-31", "end_date": "2026-08-02"},
            "totals": zero,
            "daily": [
                {"date": "2026-07-31", **zero},
                {"date": "2026-08-01", **zero},
                {"date": "2026-08-02", **zero},
            ],
            "by_model": [],
            "by_model_family": [],
            "by_business_unit": [],
        }
        gateway_client.list_models_v1_info.assert_not_called()
        gateway_client.team_daily_activity_aggregated.assert_not_called()

    def test_aggregates_usage_across_teams(self, team, project, business_unit, gateway_client):
        Project.objects.filter(pk=project.pk).update(business_unit=business_unit)
        second_project = baker.make(
            Project, name="Private second project", business_unit=business_unit
        )
        baker.make(Team, project=second_project, litellm_team_id="private-second-team")
        first_alpha = gateway_metrics(spend=2.0)
        second_alpha = gateway_metrics(spend=3.0)
        beta = gateway_metrics(spend=1.0)
        second_daily = gateway_metrics(
            api_requests=8,
            successful_requests=6,
            failed_requests=2,
            prompt_tokens=40,
            completion_tokens=20,
            total_tokens=60,
            spend=4.0,
        )
        gateway_client.list_models_v1_info.return_value = [
            {"model_name": "alpha", "litellm_params": {"ai_model_family": "Family"}},
            {"model_name": "beta", "litellm_params": {"ai_model_family": "Family"}},
        ]
        gateway_client.team_daily_activity_aggregated.return_value = {
            "results": [
                gateway_activity(
                    "2026-08-03",
                    second_daily,
                    entities={"private-second-team": second_daily},
                    model_groups={"alpha": second_alpha, "beta": beta},
                ),
                gateway_activity(
                    "2026-08-02",
                    first_alpha,
                    entities={"team-xyz": first_alpha},
                    model_groups={"alpha": first_alpha},
                ),
            ]
        }

        with patch("ai_gateway.services.timezone.localdate", return_value=date(2026, 8, 3)):
            result = UsageMetricsService(gateway_client).get_metrics()

        zero = {
            "requests": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "tokens": 0,
            "spend": 0.0,
        }
        first_day = {
            "requests": 4,
            "successful_requests": 3,
            "failed_requests": 1,
            "input_tokens": 20,
            "output_tokens": 10,
            "tokens": 30,
            "spend": 2.0,
        }
        second_day = {
            "requests": 8,
            "successful_requests": 6,
            "failed_requests": 2,
            "input_tokens": 40,
            "output_tokens": 20,
            "tokens": 60,
            "spend": 4.0,
        }
        overall = {
            "requests": 12,
            "successful_requests": 9,
            "failed_requests": 3,
            "input_tokens": 60,
            "output_tokens": 30,
            "tokens": 90,
            "spend": 6.0,
        }
        assert result["period"] == {"start_date": "2026-07-31", "end_date": "2026-08-03"}
        assert result["totals"] == overall
        assert result["daily"] == [
            {"date": "2026-07-31", **zero},
            {"date": "2026-08-01", **zero},
            {"date": "2026-08-02", **first_day},
            {"date": "2026-08-03", **second_day},
        ]
        assert result["by_model"] == [
            {"model": "alpha", "family": "Family", **second_day, "spend": 5.0},
            {"model": "beta", "family": "Family", **first_day, "spend": 1.0},
        ]
        assert result["by_model_family"] == [{"family": "Family", **overall}]
        assert result["by_business_unit"] == [
            {"business_unit": "Example Business Unit", **overall}
        ]
        response_json = json.dumps(result)
        assert "team-xyz" not in response_json
        assert "private-second-team" not in response_json
        assert "Example Project" not in response_json
        assert "Private second project" not in response_json

    def test_unknown_model_family(self, team, gateway_client):
        gateway_client.list_models_v1_info.return_value = [
            {"model_name": "known", "litellm_params": {"ai_model_family": "Known"}}
        ]
        unknown = gateway_metrics(spend=5.0)
        known = gateway_metrics(spend=2.0)
        daily = gateway_metrics(
            api_requests=8,
            successful_requests=6,
            failed_requests=2,
            prompt_tokens=40,
            completion_tokens=20,
            total_tokens=60,
            spend=7.0,
        )
        gateway_client.team_daily_activity_aggregated.return_value = {
            "results": [
                gateway_activity(
                    "2026-08-02",
                    daily,
                    entities={"team-xyz": daily},
                    model_groups={"unknown": unknown, "known": known},
                )
            ],
        }

        result = UsageMetricsService(gateway_client).get_metrics(date(2026, 8, 2))

        assert result["totals"]["spend"] == 7.0
        assert result["totals"]["requests"] == 8
        assert result["by_model"] == [
            {
                "model": "unknown",
                "family": "Unknown",
                "requests": 4,
                "successful_requests": 3,
                "failed_requests": 1,
                "input_tokens": 20,
                "output_tokens": 10,
                "tokens": 30,
                "spend": 5.0,
            },
            {
                "model": "known",
                "family": "Known",
                "requests": 4,
                "successful_requests": 3,
                "failed_requests": 1,
                "input_tokens": 20,
                "output_tokens": 10,
                "tokens": 30,
                "spend": 2.0,
            },
        ]
        assert result["by_model_family"] == [
            {
                "family": "Unknown",
                "requests": 4,
                "successful_requests": 3,
                "failed_requests": 1,
                "input_tokens": 20,
                "output_tokens": 10,
                "tokens": 30,
                "spend": 5.0,
            },
            {
                "family": "Known",
                "requests": 4,
                "successful_requests": 3,
                "failed_requests": 1,
                "input_tokens": 20,
                "output_tokens": 10,
                "tokens": 30,
                "spend": 2.0,
            },
        ]

    def test_multiple_teams_on_one_day_are_grouped_by_business_unit(
        self, team, project, business_unit, gateway_client
    ):
        Project.objects.filter(pk=project.pk).update(business_unit=business_unit)
        second_project = baker.make(Project, business_unit=business_unit)
        baker.make(Team, project=second_project, litellm_team_id="second-team")
        gateway_client.list_models_v1_info.return_value = []
        first_team = gateway_metrics(
            api_requests=2,
            successful_requests=2,
            failed_requests=0,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            spend=3.0,
        )
        second_team = gateway_metrics(
            api_requests=3,
            successful_requests=3,
            failed_requests=0,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            spend=4.0,
        )
        daily = gateway_metrics(
            api_requests=5,
            successful_requests=5,
            failed_requests=0,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            spend=7.0,
        )
        gateway_client.team_daily_activity_aggregated.return_value = {
            "results": [
                gateway_activity(
                    "2026-08-01",
                    daily,
                    entities={"team-xyz": first_team, "second-team": second_team},
                    model_groups={"alpha": daily},
                )
            ]
        }

        result = UsageMetricsService(gateway_client).get_metrics(date(2026, 8, 1))

        assert result["totals"]["requests"] == 5
        assert result["totals"]["spend"] == 7
        assert result["by_business_unit"] == [
            {
                "business_unit": "Example Business Unit",
                "requests": 5,
                "successful_requests": 5,
                "failed_requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "tokens": 0,
                "spend": 7,
            }
        ]
        assert result["by_model"][0]["requests"] == 5

    def test_business_units_are_sorted_by_spend(
        self, team, project, business_unit, gateway_client
    ):
        Project.objects.filter(pk=project.pk).update(business_unit=business_unit)
        operations = baker.make(BusinessUnit, name="Operations", code="OPS")
        operations_project = baker.make(Project, business_unit=operations)
        baker.make(Team, project=operations_project, litellm_team_id="operations-team")
        gateway_client.list_models_v1_info.return_value = []
        first_team = gateway_metrics(spend=1.0)
        operations_team = gateway_metrics(spend=5.0)
        daily = gateway_metrics(
            api_requests=8,
            successful_requests=6,
            failed_requests=2,
            prompt_tokens=40,
            completion_tokens=20,
            total_tokens=60,
            spend=6.0,
        )
        gateway_client.team_daily_activity_aggregated.return_value = {
            "results": [
                gateway_activity(
                    "2026-08-01",
                    daily,
                    entities={"team-xyz": first_team, "operations-team": operations_team},
                    model_groups={"alpha": daily},
                )
            ]
        }

        result = UsageMetricsService(gateway_client).get_metrics(date(2026, 8, 1))

        assert result["by_business_unit"] == [
            {
                "business_unit": "Operations",
                "requests": 4,
                "successful_requests": 3,
                "failed_requests": 1,
                "input_tokens": 20,
                "output_tokens": 10,
                "tokens": 30,
                "spend": 5.0,
            },
            {
                "business_unit": "Example Business Unit",
                "requests": 4,
                "successful_requests": 3,
                "failed_requests": 1,
                "input_tokens": 20,
                "output_tokens": 10,
                "tokens": 30,
                "spend": 1.0,
            },
        ]

    def test_long_reporting_period_uses_non_overlapping_windows(self, team, gateway_client):
        gateway_client.list_models_v1_info.return_value = []
        first_day = gateway_metrics(spend=2.0)
        second_day = gateway_metrics(spend=3.0)
        gateway_client.team_daily_activity_aggregated.side_effect = [
            {
                "results": [
                    gateway_activity(
                        "2027-09-04",
                        first_day,
                        entities={"team-xyz": first_day},
                        model_groups={"alpha": first_day},
                    )
                ]
            },
            {
                "results": [
                    gateway_activity(
                        "2027-09-05",
                        second_day,
                        entities={"team-xyz": second_day},
                        model_groups={"alpha": second_day},
                    )
                ]
            },
        ]

        result = UsageMetricsService(gateway_client).get_metrics(date(2027, 9, 6))

        assert gateway_client.team_daily_activity_aggregated.call_args_list == [
            call(team_ids=["team-xyz"], start_date="2026-07-31", end_date="2027-09-04"),
            call(team_ids=["team-xyz"], start_date="2027-09-05", end_date="2027-09-06"),
        ]
        assert result["totals"]["spend"] == 5
        assert result["daily"][-3]["spend"] == 2
        assert result["daily"][-2]["spend"] == 3
        assert result["daily"][-1]["spend"] == 0
        assert result["by_model"][0]["spend"] == 5
        assert result["by_business_unit"][0]["spend"] == 5

    def test_before_usage_start_raises_without_requesting_activity(self, team, gateway_client):
        with pytest.raises(ValueError) as error:
            UsageMetricsService(gateway_client).get_metrics(date(2026, 7, 30))

        assert str(error.value) == (
            "Reporting date 2026-07-30 is before the start of metrics period 2026-07-31"
        )
        gateway_client.team_daily_activity_aggregated.assert_not_called()
