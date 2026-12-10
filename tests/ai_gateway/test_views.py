from datetime import date
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker
from pytest_django.asserts import (
    assertContains,
    assertInHTML,
    assertNotContains,
    assertTemplateNotUsed,
    assertTemplateUsed,
)

from ai_gateway.exceptions import AIGatewayAPIError, AIGatewayTransportError
from ai_gateway.filtering import VISIBLE_LIMIT
from ai_gateway.models import Key
from ai_gateway.services import MetricsService, UsageService
from projects.models import ProjectPermission

PLAINTEXT_KEY = "sk-plaintext-key-value-123456"


def budget_limit_service(reached: bool):
    service = MagicMock()
    service.__enter__.return_value = service
    service.__exit__.return_value = False
    service.is_at_budget_limit.return_value = reached
    return service


def metrics_dashboard_data():
    return {
        "adoption": {
            "totals": {"users": 3, "projects": 2, "keys": 7},
            "daily": [
                {
                    "date": "2026-07-31",
                    "new_users": 1,
                    "total_users": 1,
                    "new_projects": 0,
                    "total_projects": 0,
                },
                {
                    "date": "2026-08-01",
                    "new_users": 1,
                    "total_users": 2,
                    "new_projects": 1,
                    "total_projects": 1,
                },
                {
                    "date": "2026-08-02",
                    "new_users": 0,
                    "total_users": 2,
                    "new_projects": 0,
                    "total_projects": 1,
                },
                {
                    "date": "2026-11-10",
                    "new_users": 1,
                    "total_users": 3,
                    "new_projects": 0,
                    "total_projects": 1,
                },
                {
                    "date": "2026-12-09",
                    "new_users": 0,
                    "total_users": 3,
                    "new_projects": 1,
                    "total_projects": 2,
                },
            ],
            "projects_by_business_unit": [{"business_unit": "Operations", "projects": 2}],
        },
        "usage": {
            "period": {"start_date": "2026-07-31", "end_date": "2026-12-09"},
            "totals": {"requests": 19, "tokens": 320, "spend": 4.5},
            "daily": [
                {"date": "2026-07-31", "requests": 2, "tokens": 40, "spend": 0.5},
                {"date": "2026-08-01", "requests": 3, "tokens": 50, "spend": 1.0},
                {"date": "2026-08-02", "requests": 0, "tokens": 0, "spend": 0.0},
                {"date": "2026-11-10", "requests": 5, "tokens": 90, "spend": 1.5},
                {"date": "2026-12-09", "requests": 9, "tokens": 140, "spend": 1.5},
            ],
            "by_business_unit": [
                {
                    "business_unit": "Operations",
                    "requests": 19,
                    "tokens": 320,
                    "spend": 4.5,
                }
            ],
            "by_model_family": [
                {"family": "Example model family", "requests": 19, "tokens": 320, "spend": 4.5}
            ],
            "by_model": [
                {
                    "model": "example-model",
                    "family": "Example model family",
                    "requests": 19,
                    "tokens": 320,
                    "spend": 4.5,
                }
            ],
        },
    }


class TestMetricsDashboardView:
    def test_redirects_anonymous_user_to_login(self, client):
        with patch("ai_gateway.views.MetricsService.from_settings") as from_settings:
            response = client.get(reverse("metrics"))

        assert response.status_code == 302
        from_settings.assert_not_called()

    @pytest.mark.parametrize("is_staff", [False, True])
    def test_denies_non_superuser(self, client, user, is_staff):
        user.is_staff = is_staff
        user.save(update_fields=["is_staff"])
        client.force_login(user)

        with patch("ai_gateway.views.MetricsService.from_settings") as from_settings:
            response = client.get(reverse("metrics"))

        assert response.status_code == 403
        from_settings.assert_not_called()

    def test_renders_metrics_for_superuser(self, client, superuser):
        client.force_login(superuser)
        metrics = metrics_dashboard_data()
        metrics["usage"]["totals"] = {"requests": 1234567, "tokens": 1472184, "spend": 1234.56}
        service = MagicMock()
        service.__enter__.return_value = service
        service.__exit__.return_value = False
        service.get_metrics.return_value = metrics

        with patch.object(MetricsService, "from_settings", return_value=service):
            response = client.get(reverse("metrics"))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/metrics.html")
        assertContains(response, "Metrics dashboard")
        assert response.context["summary_metrics"][1:3] == [
            {"label": "Projects", "value": 2},
            {"label": "Keys", "value": 7},
        ]
        assertContains(response, "New and total users")
        assertContains(response, "New and total projects")
        assertContains(response, "Daily usage")
        assertContains(response, "Business unit breakdown")
        assertContains(response, "Model breakdown")
        assertContains(response, "31/7/2026")
        assertContains(response, "Spend by business unit")
        assertContains(response, "Spend by model")
        assertContains(response, "Projects by business unit")
        assertContains(response, "Requests by business unit")
        assertContains(response, "Tokens by business unit")
        assertContains(response, "1,234,567")
        assertContains(response, "1,472,184")
        assertContains(response, "$1,234.56")
        assertContains(response, "example-model")
        assertContains(response, "Example model family")
        assertContains(response, "Click the zoom icon above a daily chart")
        assertContains(response, "adjust the blue slider below each chart")
        assertContains(response, "Each daily chart has an independent date range")
        assertNotContains(response, "View data for New and total users")
        assertNotContains(response, "View data for New and total projects")
        assertNotContains(response, "View data for Daily AI Gateway requests")
        assertNotContains(response, ">View data for Spend</span>")
        assertContains(response, "View data for Requests by business unit")
        assertContains(response, '<details class="govuk-details">', count=6)
        assertNotContains(response, 'href="#model-spend-table"')
        assertContains(response, "$4.50")
        content = response.content.decode()
        model_chart_data = content.index('id="model-spend-chart-data"')
        model_chart_start = content.rindex(
            '<section class="govuk-!-margin-bottom-6">', 0, model_chart_data
        )
        model_chart_end = content.index("</section>", model_chart_data) + len("</section>")
        model_chart = content[model_chart_start:model_chart_end]
        assert "data-fit-rows" in model_chart
        assert content.count("data-fit-rows") == 1
        assertInHTML(
            '<span class="govuk-details__summary-text">View data for Spend by model</span>',
            model_chart,
        )
        assertInHTML(
            '<tr class="govuk-table__row">'
            '<th scope="row" class="govuk-table__header">example-model</th>'
            '<td class="govuk-table__cell">Example model family</td>'
            '<td class="govuk-table__cell govuk-table__cell--numeric">$4.50</td></tr>',
            model_chart,
        )
        assertInHTML(
            '<tr class="govuk-table__row">'
            '<th scope="row" class="govuk-table__header">Operations</th>'
            '<td class="govuk-table__cell govuk-table__cell--numeric">19</td></tr>',
            response.content.decode(),
        )
        assertNotContains(response, "Apply date range")
        assertNotContains(response, 'type="date"')
        assert response.context["adoption_charts"][0]["data"]["data_zoom"] == {
            "start": "2026-11-10",
        }
        assert response.context["adoption_charts"][0]["data"]["series"][0]["values"] == [
            1,
            1,
            0,
            1,
            0,
        ]
        assert response.context["adoption_charts"][1]["data"]["series"][0]["values"] == [
            0,
            1,
            0,
            0,
            1,
        ]
        service.get_metrics.assert_called_once_with()
        service.__exit__.assert_called_once()

    def test_model_chart_excludes_unused_models_but_table_keeps_them(self, client, superuser):
        client.force_login(superuser)
        metrics = metrics_dashboard_data()
        metrics["usage"]["by_model"] = [
            {"model": "requests-only", "family": "Family", "requests": 1, "tokens": 0, "spend": 0},
            {"model": "tokens-only", "family": "Family", "requests": 0, "tokens": 1, "spend": 0},
            {
                "model": "small-spend",
                "family": "Family",
                "requests": 0,
                "tokens": 0,
                "spend": 0.001,
            },
            {"model": "unused", "family": "Unknown", "requests": 0, "tokens": 0, "spend": 0},
        ]
        service = MagicMock()
        service.__enter__.return_value = service
        service.get_metrics.return_value = metrics

        with patch.object(MetricsService, "from_settings", return_value=service):
            response = client.get(reverse("metrics"))

        chart = response.context["model_charts"][0]
        assert chart["data"]["labels"] == ["small-spend", "tokens-only", "requests-only"]
        assert chart["data"]["values"] == [0.001, 0, 0]
        assertContains(response, "unused")
        assert chart["table_rows"][-1] == ("unused", 0, "Unknown")

    def test_model_table_remains_available_when_all_models_are_unused(self, client, superuser):
        client.force_login(superuser)
        metrics = metrics_dashboard_data()
        metrics["usage"]["by_model"] = [
            {"model": "unused", "family": "Unknown", "requests": 0, "tokens": 0, "spend": 0}
        ]
        service = MagicMock()
        service.__enter__.return_value = service
        service.get_metrics.return_value = metrics

        with patch.object(MetricsService, "from_settings", return_value=service):
            response = client.get(reverse("metrics"))

        assertNotContains(response, 'id="model-spend-chart-data"')
        assertContains(response, "No chart data is available for this period.")
        assertContains(response, "View data for Spend by model")
        assertContains(response, "unused")

    def test_shows_gateway_error_to_superuser(self, client, superuser):
        client.force_login(superuser)
        service = MagicMock()
        service.__enter__.return_value = service
        service.__exit__.return_value = False
        service.get_metrics.side_effect = AIGatewayTransportError("unavailable")

        with (
            patch.object(MetricsService, "from_settings", return_value=service),
            patch("ai_gateway.views.sentry_sdk.capture_exception") as capture_exception,
        ):
            response = client.get(reverse("metrics"))

        assert response.status_code == 200
        assertContains(response, "AI Gateway usage metrics are temporarily unavailable.")
        assertNotContains(response, "New and total users")
        capture_exception.assert_called_once_with(service.get_metrics.side_effect)
        service.__exit__.assert_called_once()


class TestKeyListView:
    def test_renders_for_member(self, client, user, project):
        client.force_login(user)
        response = client.get(reverse("ai_gateway:key_list", args=[project.uuid]))
        current_ai_gateway_link = (
            f'<a href="{reverse("ai_gateway:key_list", args=[project.uuid])}" '
            'aria-current="location">API keys</a>'
        )

        assert response.status_code == 200
        assert "ai_gateway/key-list.html" in [t.name for t in response.templates]
        assertContains(response, 'aria-current="location"', count=1)
        assertInHTML(current_ai_gateway_link, response.content.decode())

    def test_shows_budget_limit_warning(self, client, user, project, team_without_key):
        client.force_login(user)
        service = budget_limit_service(reached=True)

        with patch("ai_gateway.mixins.UsageService.from_settings", return_value=service):
            response = client.get(reverse("ai_gateway:key_list", args=[project.uuid]))

        assertContains(
            response,
            '<h2 class="moj-alert__heading">You\'ve spent 100% of your monthly budget</h2>',
            html=True,
        )
        service.is_at_budget_limit.assert_called_once()

    def test_lists_existing_keys(self, client, user, project, key):
        client.force_login(user)
        response = client.get(reverse("ai_gateway:key_list", args=[project.uuid]))

        assertContains(response, key.litellm_token)

    def test_lists_manage_link_to_key_detail(self, client, user, project, key):
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_list", args=[project.uuid]))

        assertContains(
            response,
            f'href="{reverse("ai_gateway:key_detail", args=[project.uuid, key.pk])}"',
        )

    def test_non_member_gets_404(self, client, non_project_user, project):
        client.force_login(non_project_user)
        response = client.get(reverse("ai_gateway:key_list", args=[project.uuid]))

        assert response.status_code == 404

    def test_superuser_can_view_keys_without_membership(self, client, superuser, project):
        client.force_login(superuser)

        response = client.get(reverse("ai_gateway:key_list", args=[project.uuid]))

        assert response.status_code == 200


class TestKeyCreateView:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def test_get_renders_form(self, client, user, project, key_service):
        client.force_login(user)
        response = client.get(reverse("ai_gateway:key_create", args=[project.uuid]))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-create.html")
        assertContains(response, 'data-module="moj-multi-select"')
        assertContains(response, "gpt-4")

    def test_post_redirects_to_confirm_with_params(self, client, user, project, key_service):
        client.force_login(user)

        response = client.post(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            data={"name": "primary-key", "models": ["gpt-4", "claude-3"]},
        )

        assert response.status_code == 302
        confirm_url = reverse("ai_gateway:key_create_confirm", args=[project.uuid])
        assert response.url.startswith(f"{confirm_url}?")
        assert "name=primary-key" in response.url
        assert "models=gpt-4" in response.url
        assert "models=claude-3" in response.url
        key_service.create_key.assert_not_called()
        assert not Key.objects.filter(project=project).exists()

    def test_get_prefills_name_and_selection_from_params(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            data={"name": "primary-key", "models": ["claude-3"]},
        )

        assert response.status_code == 200
        assertContains(response, 'value="primary-key"')
        assertContains(
            response,
            '<input class="govuk-checkboxes__input" id="models-1" '
            'name="models" type="checkbox" value="claude-3" checked>',
            html=True,
        )

    def test_post_rejects_unknown_model(self, client, user, project, key_service):
        client.force_login(user)

        response = client.post(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            data={"name": "primary-key", "models": ["not-a-model"]},
        )

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-create.html")
        key_service.create_key.assert_not_called()

    def test_post_requires_at_least_one_model(self, client, user, project, key_service):
        client.force_login(user)

        response = client.post(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            data={"name": "primary-key"},
        )

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-create.html")
        assert not Key.objects.filter(project=project).exists()
        key_service.create_key.assert_not_called()

    def test_post_duplicate_name_returns_form_error_without_calling_service(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.post(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            data={"name": key.name, "models": ["gpt-4"]},
        )

        assert response.status_code == 200
        assertContains(response, "A key with this name already exists for this project.")
        key_service.create_key.assert_not_called()

    def test_non_member_gets_404(self, client, non_project_user, project, key_service):
        client.force_login(non_project_user)

        response = client.post(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            data={"name": "primary-key", "models": ["gpt-4"]},
        )

        assert response.status_code == 404
        assert not Key.objects.filter(project=project).exists()
        key_service.create_key.assert_not_called()

    def test_member_can_manage_api_keys_can_access(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_create", args=[project.uuid]))

        assert response.status_code == 200

    def test_denied_without_manage_api_keys_permission(
        self, client, project, project_member_without_permissions
    ):
        client.force_login(project_member_without_permissions)

        response = client.get(reverse("ai_gateway:key_create", args=[project.uuid]))

        assert response.status_code == 403


class TestKeyCreateViewFiltering:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def test_get_renders_provider_and_family_filters(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_create", args=[project.uuid]))
        key_create_url = reverse("ai_gateway:key_create", args=[project.uuid])

        assertContains(response, 'name="provider"')
        assertContains(response, 'name="family"')
        assertContains(response, "OpenAI")
        assertContains(response, "Anthropic")
        assertContains(response, "GPT")
        assertContains(response, "Claude")
        assertContains(response, f'hx-get="{key_create_url}"', count=2)

    def test_filters_models_by_provider(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            {"provider": "Anthropic"},
        )

        assertContains(response, 'value="claude-3"')
        assertNotContains(response, 'value="gpt-4"')

    def test_htmx_request_returns_the_fragment_only(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            headers={"HX-Request": "true"},
        )

        assert response.status_code == 200
        assertTemplateUsed(response, "includes/ai_gateway/_model_list.html")
        assertTemplateNotUsed(response, "ai_gateway/key-create.html")
        assertContains(response, 'data-module="moj-multi-select"')

    def test_selection_outside_the_filter_is_pinned_at_top_of_model_list(
        self, client, user, project, key_service
    ):
        client.force_login(user)

        response = client.get(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            {"provider": "Anthropic", "models": ["gpt-4"]},
        )

        assertContains(
            response,
            '<input class="govuk-checkboxes__input" id="models-1" '
            'name="models" type="checkbox" value="gpt-4" checked>',
            html=True,
        )
        assertNotContains(
            response,
            '<input type="hidden" name="models" value="gpt-4">',
        )
        assertContains(response, 'value="claude-3"')

    def test_show_more_reveals_all_matches(self, client, user, project, key_service):
        key_service.list_available_models.return_value = [
            {
                "model_name": f"model-{index}",
                "display_name": f"Model {index}",
                "family": "Test",
                "provider": "TestProvider",
                "input_cost_per_million": 1.0,
                "output_cost_per_million": 2.0,
            }
            for index in range(12)
        ]
        client.force_login(user)

        collapsed = client.get(reverse("ai_gateway:key_create", args=[project.uuid]))

        assertContains(collapsed, "Show all")
        assertContains(collapsed, 'value="model-0"')
        assertNotContains(collapsed, 'value="model-11"')

        expanded = client.get(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            {"expanded": "1"},
        )

        assertContains(expanded, 'value="model-11"')
        assertNotContains(expanded, "Show all")

    def test_selected_match_is_pinned_ahead_of_the_visible_limit(
        self, client, user, project, key_service
    ):
        key_service.list_available_models.return_value = [
            {
                "model_name": f"model-{index}",
                "display_name": f"Model {index}",
                "family": "Test",
                "provider": "TestProvider",
                "input_cost_per_million": 1.0,
                "output_cost_per_million": 2.0,
            }
            for index in range(12)
        ]
        client.force_login(user)

        response = client.get(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            {"models": ["model-11"]},
        )

        assertContains(
            response,
            '<input class="govuk-checkboxes__input" id="models-1" '
            'name="models" type="checkbox" value="model-11" checked>',
            html=True,
        )
        assertNotContains(
            response,
            '<input type="hidden" name="models" value="model-11">',
        )

    def test_selections_beyond_the_visible_limit_are_kept_as_hidden_inputs(
        self, client, user, project, key_service
    ):
        total_models = VISIBLE_LIMIT + 2
        key_service.list_available_models.return_value = [
            {
                "model_name": f"model-{index}",
                "display_name": f"Model {index}",
                "family": "Test",
                "provider": "TestProvider",
                "input_cost_per_million": 1.0,
                "output_cost_per_million": 2.0,
            }
            for index in range(total_models)
        ]
        client.force_login(user)
        selected_models = [f"model-{index}" for index in range(VISIBLE_LIMIT + 1)]
        last_selected_model = selected_models[-1]
        last_visible_model = selected_models[-2]

        response = client.get(
            reverse("ai_gateway:key_create", args=[project.uuid]),
            {"models": selected_models},
        )

        assertContains(
            response,
            f'<input type="hidden" name="models" value="{last_selected_model}">',
            html=True,
        )
        assertNotContains(response, f'value="{last_selected_model}" checked')
        assertContains(
            response,
            f'<input class="govuk-checkboxes__input" id="models-{VISIBLE_LIMIT}" '
            f'name="models" type="checkbox" value="{last_visible_model}" checked>',
            html=True,
        )


class TestKeyModelChangeView:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def _change_url(self, project, key):
        return reverse("ai_gateway:key_model_change", args=[project.uuid, key.pk])

    def _review_url(self, project, key):
        return reverse("ai_gateway:key_model_change_review", args=[project.uuid, key.pk])

    def _detail_url(self, project, key):
        return reverse("ai_gateway:key_detail", args=[project.uuid, key.pk])

    def test_denied_without_manage_api_keys_permission(
        self, client, project, key, key_service, project_member_without_permissions
    ):
        client.force_login(project_member_without_permissions)

        change_response = client.get(self._change_url(project, key))
        review_response = client.get(self._review_url(project, key))

        assert change_response.status_code == 403
        assert review_response.status_code == 403

    def test_get_renders_form_with_current_key_models_selected(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.get(self._change_url(project, key))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-model-change.html")
        assertContains(response, "Change models")
        assertContains(response, "gpt-4")
        assertContains(
            response,
            '<input class="govuk-checkboxes__input" id="models-1" '
            'name="models" type="checkbox" value="gpt-4" checked>',
            html=True,
        )

    def test_get_uses_submitted_models_over_current_models(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.get(self._change_url(project, key), {"models": ["claude-3"]})

        assertContains(
            response,
            '<input class="govuk-checkboxes__input" id="models-1" '
            'name="models" type="checkbox" value="claude-3" checked>',
            html=True,
        )
        assertContains(
            response,
            '<input class="govuk-checkboxes__input" id="models-2" '
            'name="models" type="checkbox" value="gpt-4">',
            html=True,
        )

    def test_htmx_request_returns_fragment_only(self, client, user, project, key, key_service):
        client.force_login(user)

        response = client.get(self._change_url(project, key), headers={"HX-Request": "true"})

        assert response.status_code == 200
        assertTemplateUsed(response, "includes/ai_gateway/_model_list.html")
        assertTemplateNotUsed(response, "ai_gateway/key-model-change.html")

    def test_selection_outside_filter_is_pinned_at_top_of_model_list(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.get(
            self._change_url(project, key),
            {"provider": "Anthropic", "models": ["gpt-4"]},
        )

        assertContains(
            response,
            '<input class="govuk-checkboxes__input" id="models-1" '
            'name="models" type="checkbox" value="gpt-4" checked>',
            html=True,
        )
        assertNotContains(
            response,
            '<input type="hidden" name="models" value="gpt-4">',
        )
        assert response.content.decode().index("GPT-4") < response.content.decode().index(
            "Claude 3"
        )

    def test_current_selections_are_pinned_when_changing_provider(
        self, client, user, project, key, key_service
    ):
        key_service.list_available_models.return_value.extend(
            [
                {
                    "model_name": "gemini-2",
                    "display_name": "Gemini 2",
                    "family": "Gemini",
                    "provider": "Google",
                    "input_cost_per_million": 1.0,
                    "output_cost_per_million": 2.0,
                },
                {
                    "model_name": "llama-4",
                    "display_name": "Llama 4",
                    "family": "Llama",
                    "provider": "Meta",
                    "input_cost_per_million": 1.0,
                    "output_cost_per_million": 2.0,
                },
            ]
        )
        client.force_login(user)

        response = client.get(
            self._change_url(project, key),
            {
                "provider": "OpenAI",
                "models": ["claude-3", "gemini-2", "llama-4"],
            },
        )

        content = response.content.decode()
        assert content.index("Claude 3") < content.index("Gemini 2") < content.index("Llama 4")
        assert content.index("Llama 4") < content.index("GPT-4")
        assertNotContains(response, 'type="hidden" name="models"')

    def test_post_redirects_to_review_with_models(self, client, user, project, key, key_service):
        client.force_login(user)

        response = client.post(
            self._change_url(project, key),
            data={"models": ["gpt-4", "claude-3"]},
        )

        assert response.status_code == 302
        assert response.url.startswith(f"{self._review_url(project, key)}?")
        assert "models=gpt-4" in response.url
        assert "models=claude-3" in response.url

    def test_post_requires_at_least_one_model(self, client, user, project, key, key_service):
        client.force_login(user)

        response = client.post(self._change_url(project, key), data={})

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-model-change.html")
        assertContains(response, "Select at least one AI model to continue")

    def test_post_requires_at_least_one_model_change(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.post(
            self._change_url(project, key),
            data={"models": ["gpt-4"]},
        )

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-model-change.html")
        assertContains(response, "Make changes to continue")

    def test_review_page_shows_added_removed_and_retained_models(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.get(self._review_url(project, key), {"models": ["claude-3"]})

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-model-change-review.html")
        assertContains(response, 'class="govuk-summary-card"')
        assertContains(response, "Models")
        assertContains(
            response,
            f'href="{self._change_url(project, key)}?models=claude-3"',
        )
        assertContains(response, "Added")
        assertContains(response, "Removed")
        assertContains(response, "Retained")
        assertContains(response, "Claude 3")
        assertContains(response, "GPT-4")
        assertContains(response, "None")

    def test_review_page_without_selected_models_redirects_to_change(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.get(self._review_url(project, key))

        assert response.status_code == 302
        assert response.url.startswith(f"{self._change_url(project, key)}?")
        assert "show_errors=1" in response.url

    def test_review_post_updates_models_and_redirects_to_detail(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.post(
            self._review_url(project, key),
            data={"models": ["claude-3"]},
        )

        assert response.status_code == 302
        assert response.url == self._detail_url(project, key)
        key_service.update_models_for_key.assert_called_once_with(
            key=key,
            models=["claude-3"],
            changed_by=user,
        )
        assert client.session["success_message"] == {
            "heading": "Models changed",
            "message": "You've updated the models for this key",
        }

    def test_review_post_without_selected_models_redirects_to_change(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.post(self._review_url(project, key), data={})

        assert response.status_code == 302
        assert response.url.startswith(f"{self._change_url(project, key)}?")
        assert "show_errors=1" in response.url
        key_service.update_models_for_key.assert_not_called()

    def test_review_post_without_model_changes_redirects_to_change_with_errors(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.post(self._review_url(project, key), data={"models": ["gpt-4"]})

        assert response.status_code == 302
        assert response.url.startswith(f"{self._change_url(project, key)}?")
        assert "models=gpt-4" in response.url
        assert "show_errors=1" in response.url
        key_service.update_models_for_key.assert_not_called()

    def test_review_post_gateway_error_redirects_to_detail_with_error_message(
        self, client, user, project, key, key_service
    ):
        key_service.update_models_for_key.side_effect = AIGatewayAPIError(500, "gateway error")
        client.force_login(user)

        with patch("ai_gateway.views.sentry_sdk.capture_exception") as capture_exception:
            response = client.post(
                self._review_url(project, key),
                data={"models": ["claude-3"]},
            )

        assert response.status_code == 302
        assert response.url == self._detail_url(project, key)
        assert client.session["error_message"]["heading"] == "Could not update models"
        capture_exception.assert_called_once()

    def test_non_member_gets_404_on_change_and_review(
        self, client, non_project_user, project, key, key_service
    ):
        client.force_login(non_project_user)

        change_response = client.get(self._change_url(project, key))
        review_response = client.get(self._review_url(project, key))

        assert change_response.status_code == 404
        assert review_response.status_code == 404

    def test_key_from_another_project_gets_404(self, client, user, project, key_service):
        other_project = baker.make("projects.Project", created_by=user)
        baker.make(
            "projects.ProjectMembership",
            project=other_project,
            user=user,
        )
        other_key = baker.make(
            "ai_gateway.Key",
            project=other_project,
            name="other-project-key",
            litellm_secret="sk-other-project-secret",
            litellm_alias="alias-other-project-key",
            litellm_token="token-other-project-key",
            masked_key="sk-oth...key",
            created_by=user,
        )
        client.force_login(user)

        change_response = client.get(
            reverse("ai_gateway:key_model_change", args=[project.uuid, other_key.pk])
        )
        review_response = client.get(
            reverse("ai_gateway:key_model_change_review", args=[project.uuid, other_key.pk])
        )

        assert change_response.status_code == 404
        assert review_response.status_code == 404


class TestKeyCreateConfirmView:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def _confirm_url(self, project):
        return reverse("ai_gateway:key_create_confirm", args=[project.uuid])

    def test_get_renders_confirmation_page(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(
            self._confirm_url(project),
            data={"name": "primary-key", "models": ["gpt-4", "claude-3"]},
        )

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-create-confirm.html")
        assertContains(response, "primary-key")
        assertContains(response, "GPT-4")
        assertContains(response, "Claude 3")

    def test_get_without_params_redirects_to_key_create(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(self._confirm_url(project))

        assert response.status_code == 302
        assert response.url.startswith(reverse("ai_gateway:key_create", args=[project.uuid]))

    def test_get_without_models_redirects_to_key_create(self, client, user, project, key_service):
        client.force_login(user)

        response = client.get(self._confirm_url(project), data={"name": "primary-key"})

        assert response.status_code == 302
        assert response.url.startswith(reverse("ai_gateway:key_create", args=[project.uuid]))

    def test_post_creates_key_and_renders_created_page(self, client, user, project, key_service):
        key_service.create_key.return_value = (PLAINTEXT_KEY, 1)
        client.force_login(user)

        response = client.post(
            self._confirm_url(project),
            data={"name": "primary-key", "models": ["gpt-4", "claude-3"]},
        )

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-created.html")
        assertContains(response, PLAINTEXT_KEY)
        assertContains(
            response,
            f'href="{reverse("ai_gateway:key_detail", args=[project.uuid, 1])}"',
        )
        assert "no-store" in response["Cache-Control"]
        key_service.create_key.assert_called_once_with(
            project=project,
            name="primary-key",
            models=["gpt-4", "claude-3"],
            created_by=user,
        )

    def test_post_without_data_redirects_to_key_create(self, client, user, project, key_service):
        client.force_login(user)

        response = client.post(self._confirm_url(project))

        assert response.status_code == 302
        assert response.url.startswith(reverse("ai_gateway:key_create", args=[project.uuid]))
        key_service.create_key.assert_not_called()

    def test_post_gateway_error_propagates(self, client, user, project, key_service):
        key_service.create_key.side_effect = AIGatewayAPIError(500, "gateway error")
        client.force_login(user)

        with pytest.raises(AIGatewayAPIError):
            client.post(
                self._confirm_url(project),
                data={"name": "primary-key", "models": ["gpt-4"]},
            )

    def test_post_duplicate_name_redirects_to_key_create(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.post(
            self._confirm_url(project),
            data={"name": key.name, "models": ["gpt-4"]},
        )

        assert response.status_code == 302
        assert response.url.startswith(reverse("ai_gateway:key_create", args=[project.uuid]))
        key_service.create_key.assert_not_called()

    def test_non_member_gets_404(self, client, non_project_user, project, key_service):
        client.force_login(non_project_user)

        response = client.get(self._confirm_url(project))

        assert response.status_code == 404

    def test_denied_without_manage_api_keys_permission(
        self, client, project, key_service, project_member_without_permissions
    ):
        client.force_login(project_member_without_permissions)

        response = client.get(self._confirm_url(project))

        assert response.status_code == 403


class TestKeyDetailView:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def test_renders_for_member(self, client, user, project, key, key_service):
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_detail", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-detail.html")
        assertContains(response, key.name)
        assertContains(response, key.litellm_token)
        assertContains(response, "gpt-4")
        assertContains(
            response,
            f'href="{reverse("ai_gateway:key_revoke", args=[project.uuid, key.pk])}"',
        )
        assertContains(
            response,
            f'href="{reverse("ai_gateway:key_model_change", args=[project.uuid, key.pk])}"',
        )

    def test_shows_budget_limit_warning(
        self, client, user, project, key, key_service, team_without_key
    ):
        client.force_login(user)
        service = budget_limit_service(reached=True)

        with patch("ai_gateway.mixins.UsageService.from_settings", return_value=service):
            response = client.get(reverse("ai_gateway:key_detail", args=[project.uuid, key.pk]))

        assertContains(
            response,
            '<h2 class="moj-alert__heading">You\'ve spent 100% of your monthly budget</h2>',
            html=True,
        )
        service.is_at_budget_limit.assert_called_once()

    def test_renders_none_when_key_uses_no_default_models(
        self, client, user, project, key, key_service
    ):
        key_service.get_models_for_key.return_value = ["no-default-models"]
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_detail", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertContains(response, "None")
        assertNotContains(response, "no-default-models")

    def test_renders_fallback_message_when_gateway_call_fails(
        self, client, user, project, key, key_service
    ):
        key_service.get_models_for_key.side_effect = AIGatewayAPIError(503, "gateway unavailable")
        client.force_login(user)
        expected_error_message = (
            "Error retrieving models from the AI Gateway. "
            "Please contact support if the issue persists."
        )

        with patch("ai_gateway.views.sentry_sdk.capture_exception") as capture_exception:
            response = client.get(reverse("ai_gateway:key_detail", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertContains(response, expected_error_message)
        capture_exception.assert_called_once()

    def test_non_member_gets_404(self, client, non_project_user, project, key):
        client.force_login(non_project_user)

        response = client.get(reverse("ai_gateway:key_detail", args=[project.uuid, key.pk]))

        assert response.status_code == 404

    def test_hides_manage_buttons_without_manage_api_keys_permission(
        self, client, project, key, project_member_without_permissions
    ):
        client.force_login(project_member_without_permissions)

        response = client.get(reverse("ai_gateway:key_detail", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertContains(
            response,
            f'href="{reverse("ai_gateway:key_history", args=[project.uuid, key.pk])}"',
        )
        assertNotContains(
            response,
            f'href="{reverse("ai_gateway:key_model_change", args=[project.uuid, key.pk])}"',
        )
        assertNotContains(
            response,
            f'href="{reverse("ai_gateway:key_regenerate", args=[project.uuid, key.pk])}"',
        )
        assertNotContains(
            response,
            f'href="{reverse("ai_gateway:key_revoke", args=[project.uuid, key.pk])}"',
        )

    def test_key_from_another_project_gets_404(self, client, user, project):
        other_project = baker.make("projects.Project", created_by=user)
        baker.make(
            "projects.ProjectMembership",
            project=other_project,
            user=user,
        )
        other_key = baker.make(
            "ai_gateway.Key",
            project=other_project,
            name="other-project-key",
            litellm_secret="sk-other-project-secret",
            litellm_alias="alias-other-project-key",
            litellm_token="token-other-project-key",
            masked_key="sk-oth...key",
            created_by=user,
        )
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_detail", args=[project.uuid, other_key.pk]))

        assert response.status_code == 404


class TestKeyHistoryView:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def test_renders_key_history(self, client, user, project, key):
        user.first_name = "Foo"
        user.last_name = "Bar"
        user.save(update_fields=["first_name", "last_name"])

        key.models = ["claude-3"]
        key._history_user = user
        key.save(update_fields=["models", "modified"])
        latest_record = key.history.latest()
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_history", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-history.html")
        assert latest_record in response.context["history_records"]
        assertContains(response, "data-sort-value=")
        assertContains(response, "Models changed")
        assertContains(response, "claude-3")
        assertContains(response, "gpt-4")
        assertContains(response, "Foo Bar")

    def test_does_not_render_history_record_without_model_changes(
        self, client, user, project, key
    ):
        user.first_name = "Unchanged"
        user.last_name = "Snapshot"
        user.save(update_fields=["first_name", "last_name"])
        key._history_user = user
        key.save()
        unchanged_record = key.history.latest()
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_history", args=[project.uuid, key.pk]))

        assert unchanged_record.model_change_type is None
        assert response.status_code == 200
        assertNotContains(response, "Unchanged Snapshot")

    def test_does_not_show_another_keys_history(self, client, user, project, key):
        other_key = baker.make(
            "ai_gateway.Key",
            project=project,
            name="other-key",
            litellm_secret="sk-other-key-secret",
            litellm_alias="other-key-alias",
            litellm_token="other-key-token",
            masked_key="sk-masked-and-secret",
            created_by=user,
            models=["other-key-only-model"],
        )
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_history", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertContains(response, "gpt-4")
        assertNotContains(response, "other-key-only-model")
        assert other_key.history.latest().models == ["other-key-only-model"]

    def test_key_from_another_project_gets_404(self, client, user, project):
        other_project = baker.make("projects.Project", created_by=user)
        baker.make("projects.ProjectMembership", project=other_project, user=user)
        other_key = baker.make(
            "ai_gateway.Key",
            project=other_project,
            name="other-project-key",
            litellm_secret="sk-other-project-secret",
            litellm_alias="other-project-key-alias",
            litellm_token="other-project-key-token",
            masked_key="sk-masked-and-secret",
            created_by=user,
        )
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_history", args=[project.uuid, other_key.pk]))

        assert response.status_code == 404

    def test_member_without_manage_api_keys_permission_can_view_history(
        self, client, project, key, project_member_without_permissions
    ):
        client.force_login(project_member_without_permissions)

        response = client.get(reverse("ai_gateway:key_history", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-history.html")

    def test_non_member_gets_404(self, client, non_project_user, project, key):
        client.force_login(non_project_user)

        response = client.get(reverse("ai_gateway:key_history", args=[project.uuid, key.pk]))

        assert response.status_code == 404


class TestKeyRegenerateView:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def test_renders_for_member(self, client, user, project, key):
        client.force_login(user)
        response = client.get(reverse("ai_gateway:key_regenerate", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assert "ai_gateway/key-regenerate.html" in [t.name for t in response.templates]

    def test_non_member_gets_404(self, client, non_project_user, project, key):
        client.force_login(non_project_user)
        response = client.get(reverse("ai_gateway:key_regenerate", args=[project.uuid, key.pk]))

        assert response.status_code == 404

    def test_denied_without_manage_api_keys_permission(
        self, client, project, key, project_member_without_permissions
    ):
        client.force_login(project_member_without_permissions)

        response = client.get(reverse("ai_gateway:key_regenerate", args=[project.uuid, key.pk]))

        assert response.status_code == 403

    def test_post_regenerates_key_and_renders_created_template(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)
        key_service.regenerate_key.return_value = PLAINTEXT_KEY

        response = client.post(reverse("ai_gateway:key_regenerate", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-created.html")
        assertContains(response, PLAINTEXT_KEY)
        assertContains(response, "Store your API key")
        key_service.regenerate_key.assert_called_once_with(
            key=key,
        )
        assert response.headers["Cache-Control"]

    def test_post_non_member_gets_404(self, client, non_project_user, project, key, key_service):
        client.force_login(non_project_user)

        response = client.post(reverse("ai_gateway:key_regenerate", args=[project.uuid, key.pk]))

        assert response.status_code == 404
        key_service.regenerate_key.assert_not_called()

    def test_post_gateway_error_redirects_to_key_detail_with_error_message(
        self, client, user, project, key, key_service
    ):
        key_service.regenerate_key.side_effect = AIGatewayAPIError(500, "gateway error")
        client.force_login(user)

        with patch("ai_gateway.views.sentry_sdk.capture_exception") as capture_exception:
            response = client.post(
                reverse("ai_gateway:key_regenerate", args=[project.uuid, key.pk])
            )

        assert response.status_code == 302
        assert response.url == reverse("ai_gateway:key_detail", args=[project.uuid, key.pk])
        key.refresh_from_db()
        assert key.litellm_secret == "sk-full-secret"  # unchanged
        capture_exception.assert_called_once()


class TestKeyRevokeView:
    @pytest.fixture(autouse=True)
    def _grant_manage_api_keys(self, project, user, grant_project_permission):
        grant_project_permission(project, user, ProjectPermission.MANAGE_API_KEYS)

    def test_get_renders_confirmation_page(self, client, user, project, key, key_service):
        client.force_login(user)

        response = client.get(reverse("ai_gateway:key_revoke", args=[project.uuid, key.pk]))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/key-revoke.html")
        assertContains(response, "Are you sure you want to revoke this API key?")

    def test_post_revokes_key_and_redirects_to_key_list(
        self, client, user, project, key, key_service
    ):
        client.force_login(user)

        response = client.post(reverse("ai_gateway:key_revoke", args=[project.uuid, key.pk]))

        assert response.status_code == 302
        assert response.url == reverse("ai_gateway:key_list", args=[project.uuid])
        key_service.delete_key.assert_called_once_with(key)
        assert client.session["success_message"] == {
            "heading": "Key revoked",
            "message": f"You've revoked {key.name}",
        }

    def test_non_member_gets_404(self, client, non_project_user, project, key, key_service):
        client.force_login(non_project_user)

        get_response = client.get(reverse("ai_gateway:key_revoke", args=[project.uuid, key.pk]))
        post_response = client.post(reverse("ai_gateway:key_revoke", args=[project.uuid, key.pk]))

        assert get_response.status_code == 404
        assert post_response.status_code == 404
        key_service.delete_key.assert_not_called()

    def test_denied_without_manage_api_keys_permission(
        self, client, project, key, key_service, project_member_without_permissions
    ):
        client.force_login(project_member_without_permissions)

        response = client.get(reverse("ai_gateway:key_revoke", args=[project.uuid, key.pk]))

        assert response.status_code == 403

    def test_key_from_another_project_gets_404(self, client, user, project, key_service):
        other_project = baker.make("projects.Project", created_by=user)
        baker.make(
            "projects.ProjectMembership",
            project=other_project,
            user=user,
        )
        other_key = baker.make(
            "ai_gateway.Key",
            project=other_project,
            name="other-project-key",
            litellm_secret="sk-other-project-secret",
            litellm_alias="alias-other-project-key",
            litellm_token="token-other-project-key",
            masked_key="sk-oth...key",
            created_by=user,
        )
        client.force_login(user)

        get_response = client.get(
            reverse("ai_gateway:key_revoke", args=[project.uuid, other_key.pk])
        )
        post_response = client.post(
            reverse("ai_gateway:key_revoke", args=[project.uuid, other_key.pk])
        )

        assert get_response.status_code == 404
        assert post_response.status_code == 404
        key_service.delete_key.assert_not_called()


class TestUsageView:
    def _mock_service_with_daily_filters(self, *, selected=False):
        service = self._mock_service_with_daily_spend()
        for dimension, identity, label in (
            ("key", "key-alias", "Example key"),
            ("model", "model-name", "Example model"),
        ):
            chart = {"labels": ["1"], "values": [2]}
            daily = {
                "choices": [(identity, label)],
                "selected": identity if selected else "",
                "label": label if selected else "",
                "rows": (
                    [
                        {
                            "date": date(2026, 1, 1),
                            "label": "1 January 2026",
                            "spend": 2,
                            "requests": 5,
                        }
                    ]
                    if selected
                    else []
                ),
                "chart_name": f"{dimension}-daily-spend",
                "chart_data": chart,
                "chart_label": f"Daily spend for {label}",
                "requests_chart_name": f"{dimension}-daily-requests",
                "requests_chart_data": {**chart, "values": [5], "value_format": "count"},
                "requests_chart_label": f"Daily requests for {label}",
            }
            service.get_usage.return_value[f"{dimension}_data"] = {
                "has_usage": True,
                "rows": [{"id": identity, "label": label, "spend": 2, "requests": 5}],
                "chart_name": f"{dimension}-spend",
                "chart_data": chart,
                "daily": daily,
            }
            if dimension == "model":
                model_data = service.get_usage.return_value["model_data"]
                for row in [*model_data["rows"], *daily["rows"]]:
                    row.update({"input_tokens": 1234, "output_tokens": 56})
                tokens = {
                    "labels": [label],
                    "series": [
                        {"name": "Input tokens", "values": [1234]},
                        {"name": "Output tokens", "values": [56]},
                    ],
                    "value_format": "count",
                }
                model_data.update(
                    {
                        "tokens_chart_data": tokens,
                        "tokens_chart_name": "model-tokens",
                        "tokens_chart_label": "Input and output tokens per model",
                    }
                )
                daily.update(
                    {
                        "tokens_chart_data": {**tokens, "labels": ["1"]},
                        "tokens_chart_name": "model-daily-tokens",
                        "tokens_chart_label": "Daily input and output tokens for Example model",
                    }
                )
        return service

    @pytest.mark.parametrize("selected", [False, True])
    @pytest.mark.parametrize("available", [False, True])
    def test_tokens_are_only_shown_in_model_monthly_and_selected_daily_sections(
        self, client, user, team, selected, available
    ):
        service = self._mock_service_with_daily_filters(selected=selected)
        model = service.get_usage.return_value["model_data"]
        if not available:
            model["tokens_chart_data"] = None
            model["daily"]["tokens_chart_data"] = None
            for row in [*model["rows"], *model["daily"]["rows"]]:
                row["input_tokens"] = None
        query = {"month": "2026-01"}
        if selected:
            query.update({"key": "key-alias", "model": "model-name"})
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(reverse("ai_gateway:usage", args=[team.project.uuid]), query)

        sections = 2 if selected else 1
        assertContains(response, 'data-chart-metric="tokens"', count=sections)
        assertContains(response, ">Input tokens</th>", count=sections)
        assertContains(response, ">Output tokens</th>", count=sections)
        before_model = response.content.decode().split('id="spend-per-model"')[0]
        assert 'data-chart-metric="tokens"' not in before_model
        assert ">Input tokens</th>" not in before_model
        for prefix in ["model", "model-daily"] if selected else ["model"]:
            assertContains(response, f'id="{prefix}-spend-tab-tokens"', count=1)
            assertContains(response, f'id="{prefix}-spend-panel-tokens"', count=1)
            if available:
                assertContains(response, f'<script id="{prefix}-tokens-chart-data"', count=1)
            else:
                assertNotContains(response, f'id="{prefix}-tokens-chart-data"')
        if available:
            assertContains(response, '"name": "Input tokens"', count=sections)
            assertContains(response, '"name": "Output tokens"', count=sections)
        else:
            assertContains(
                response, "Token data is not available for this period.", count=sections
            )
            assertContains(response, "Not available")
            assertContains(response, ">56</td>", count=sections)

    def test_daily_selectors_initially_show_placeholders_without_results(self, client, user, team):
        service = self._mock_service_with_daily_filters()
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(reverse("ai_gateway:usage", args=[team.project.uuid]))

        assertContains(response, ">Daily usage</h3>", count=2)
        assertContains(response, "Select an API key to see its daily usage for January")
        assertContains(response, "Select a model to see its daily usage for January")
        assertContains(response, 'id="id_usage_key"', count=1)
        assertContains(response, 'id="id_usage_model"', count=1)
        assertContains(response, 'for="id_usage_key"', count=1)
        assertContains(response, "Select an API key")
        assertNotContains(response, 'id="key-daily-spend-chart-data"')
        assertNotContains(response, 'id="model-daily-spend-chart-data"')
        service.get_usage.assert_called_once_with(date(2026, 1, 1))

    def test_selected_daily_usage_renders_tables_charts_and_navigation_state(
        self, client, user, team
    ):
        service = self._mock_service_with_daily_filters(selected=True)
        url = reverse("ai_gateway:usage", args=[team.project.uuid])
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(
                url,
                {"month": "2026-01", "key": "key-alias", "model": "model-name", "daily": "all"},
            )

        service.get_usage.assert_called_once_with(
            date(2026, 1, 1), key_alias="key-alias", model_name="model-name"
        )
        assert response.context["daily_filter_form"]["key"].value() == "key-alias"
        assert response.context["daily_filter_form"]["model"].value() == "model-name"
        assertContains(response, 'data-sort-value="2026-01-01"', count=2)
        assertContains(response, '<input type="hidden" name="month" value="2026-01">', count=2)
        assertContains(response, '<input type="hidden" name="daily" value="all">', count=5)
        for dimension, panel in (("key", "spend-per-key"), ("model", "spend-per-model")):
            assertContains(response, f'action="{url}#{panel}"', count=2)
            assertContains(response, f'id="id_month-{panel}"', count=1)
            for metric in ("spend", "requests"):
                assertContains(
                    response, f'<script id="{dimension}-daily-{metric}-chart-data"', count=1
                )
            html = response.content.decode()
            assert html.index(f'id="{dimension}-spend-chart-data"') < html.index(
                f'id="{panel}-daily-heading"'
            )

    @pytest.mark.parametrize(
        ("dimension", "expand_param", "panel", "show_tokens"),
        [
            ("key", "key_daily", "spend-per-key", False),
            ("model", "model_daily", "spend-per-model", True),
        ],
    )
    def test_daily_dimension_tables_preview_ten_days_and_expand_with_htmx(
        self, client, user, team, dimension, expand_param, panel, show_tokens
    ):
        service = self._mock_service_with_daily_filters(selected=True)
        daily = service.get_usage.return_value[f"{dimension}_data"]["daily"]
        daily["rows"] = [
            {
                "date": date(2026, 1, day),
                "label": f"{day} January 2026",
                "spend": day,
                "requests": day * 2,
                "input_tokens": day * 100,
                "output_tokens": day * 10,
            }
            for day in range(13, 0, -1)
        ]
        query = {"month": "2026-01", "key": "key-alias", "model": "model-name"}
        url = reverse("ai_gateway:usage", args=[team.project.uuid])
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            preview = client.get(url, query)

            assertContains(preview, "Showing 10 of 13 days", count=2)
            assertContains(preview, 'data-sort-value="2026-01-13"', count=1)
            assertNotContains(preview, 'data-sort-value="2026-01-03"')
            assertContains(preview, f"{expand_param}=all", count=2)

            expanded = client.get(
                url,
                {**query, expand_param: "all"},
                headers={"HX-Request": "true"},
            )

        assert expanded.status_code == 200
        assertTemplateUsed(expanded, "includes/ai_gateway/_usage_spend_table.html")
        assertTemplateNotUsed(expanded, "ai_gateway/usage.html")
        assertContains(expanded, 'data-sort-value="2026-01-01"', count=1)
        assertContains(expanded, 'data-sort-value="2026-01-13"', count=1)
        assertNotContains(expanded, "Showing 10 of 13 days")
        if show_tokens:
            assertContains(expanded, "Input tokens")
            assertContains(expanded, "Output tokens")
        else:
            assertNotContains(expanded, "Input tokens")
            assertNotContains(expanded, "Output tokens")

    def test_stale_daily_filters_reset_to_placeholders(self, client, user, team):
        service = self._mock_service_with_daily_filters()
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(
                reverse("ai_gateway:usage", args=[team.project.uuid]),
                {"month": "2026-01", "key": "stale-key", "model": "stale-model"},
            )

        assert response.context["daily_filter_form"]["key"].value() == ""
        assert response.context["daily_filter_form"]["model"].value() == ""
        assert response.context["usage_filters"] == {
            "key": "",
            "model": "",
            "daily": "",
            "key_daily": "",
            "model_daily": "",
        }
        assertNotContains(response, 'value="stale-key"')
        assertNotContains(response, 'value="stale-model"')

    def test_renders_paired_charts_with_unique_tabs_for_all_sections(self, client, user, team):
        service = self._mock_service_with_daily_spend()
        overview = service.get_usage.return_value["overview_data"]
        chart = {
            "labels": ["Example"],
            "values": [2],
            "category_axis_label": "Category",
            "value_axis_label": "Spend ($)",
        }
        requests_chart = {
            **chart,
            "values": [1234],
            "value_axis_label": "Requests",
            "value_format": "count",
        }
        for prefix in ("daily", "monthly"):
            overview.update(
                {
                    f"{prefix}_chart_name": f"{prefix}-spend",
                    f"{prefix}_chart_data": chart,
                    f"{prefix}_requests_chart_name": f"{prefix}-requests",
                    f"{prefix}_requests_chart_data": requests_chart,
                    f"{prefix}_requests_chart_label": f"{prefix.title()} requests",
                }
            )
        overview["monthly_spend_rows"] = [{"label": "January 2026", "spend": 2, "requests": 1234}]
        for dimension in ("key", "model"):
            service.get_usage.return_value[f"{dimension}_data"] = {
                "has_usage": True,
                "rows": [{"label": "Example", "spend": 2, "requests": 1234}],
                "chart_name": f"{dimension}-spend",
                "chart_data": chart,
                "requests_chart_name": f"{dimension}-requests",
                "requests_chart_data": requests_chart,
                "requests_chart_label": f"Requests per {dimension}",
            }

        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(reverse("ai_gateway:usage", args=[team.project.uuid]))

        assertContains(response, 'role="tablist"', count=4)
        assertContains(response, 'data-chart-metric="spend"', count=4)
        assertContains(response, 'data-chart-metric="requests"', count=4)
        assertContains(response, 'class="govuk-tabs__tab"', count=3)
        assertContains(response, '"value_format": "count"', count=4)
        for section in ("daily", "monthly", "key", "model"):
            for metric in ("spend", "requests"):
                assertContains(response, f'<script id="{section}-{metric}-chart-data"', count=1)
                assertContains(response, f'id="{section}-spend-tab-{metric}"', count=1)
                assertContains(response, f'id="{section}-spend-panel-{metric}"', count=1)
                assertContains(
                    response, f'aria-controls="{section}-spend-panel-{metric}"', count=1
                )

    def test_missing_request_data_has_a_chart_and_table_fallback(self, client, user, team):
        service = self._mock_service_with_daily_spend()
        service.get_usage.return_value["key_data"] = {
            "has_usage": True,
            "rows": [{"label": "Example", "spend": 2, "requests": None}],
            "chart_name": "key-spend",
            "chart_data": {"labels": ["Example"], "values": [2]},
            "requests_chart_name": "key-requests",
            "requests_chart_data": None,
        }
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(reverse("ai_gateway:usage", args=[team.project.uuid]))

        assertContains(response, "Request data is not available for this period.")
        assertContains(response, "Not available")
        assertContains(response, 'data-chart-metric="requests"')
        assertNotContains(response, 'id="key-requests-chart-data"')

    @freeze_time("2026-10-28 05:00:00")
    @pytest.mark.parametrize(
        ("spend", "threshold"),
        [(50.5, 50), (90.5, 90)],
    )
    def test_shows_budget_banner(self, client, user, team, spend, threshold):
        with patch("ai_gateway.services.AIGatewayClient.from_settings") as factory:
            gateway = factory.return_value
            gateway.team_info.return_value = {
                "team_info": {"created_at": "2026-09-01T00:00:00Z", "max_budget": 100}
            }
            gateway.team_daily_activity.return_value = {
                "results": [{"date": "2026-10-01", "metrics": {"spend": spend}}]
            }
            client.force_login(user)

            response = client.get(
                reverse("ai_gateway:usage", kwargs={"uuid": team.project.uuid}),
                {"month": "2026-10"},
            )

        assert response.context["overview_data"]["budget_alert_threshold"] == threshold
        assertContains(response, 'class="moj-ticket-panel app-usage-budget-banner"', count=1)
        assertContains(response, f"You've spent more than {threshold}% of your monthly budget")
        assertContains(
            response,
            "https://user-guide.data-platform.service.justice.gov.uk/support/"
            "index.html#request-an-increase-to-your-ai-usage-limits",
        )

    @freeze_time("2026-10-28 05:00:00")
    def test_hides_budget_banner_at_max_budget(self, client, user, team):
        with patch("ai_gateway.services.AIGatewayClient.from_settings") as factory:
            gateway = factory.return_value
            gateway.team_info.return_value = {
                "team_info": {"created_at": "2026-09-01T00:00:00Z", "max_budget": 100}
            }
            gateway.team_daily_activity.return_value = {
                "results": [{"date": "2026-10-01", "metrics": {"spend": 100}}]
            }
            client.force_login(user)

            response = client.get(
                reverse("ai_gateway:usage", kwargs={"uuid": team.project.uuid}),
                {"month": "2026-10"},
            )

        assert response.context["overview_data"]["budget_alert_threshold"] == 100
        assertNotContains(response, 'class="moj-ticket-panel app-usage-budget-banner"')

    @freeze_time("2026-10-28 05:00:00")
    @pytest.mark.parametrize(
        ("spend", "budget", "month"),
        [(50, 100, "2026-10"), (90.5, None, "2026-10"), (90.5, 100, "2026-09")],
    )
    def test_hides_budget_banner(self, client, user, team, spend, budget, month):
        with patch("ai_gateway.services.AIGatewayClient.from_settings") as factory:
            gateway = factory.return_value
            gateway.team_info.return_value = {
                "team_info": {"created_at": "2026-09-01T00:00:00Z", "max_budget": budget}
            }
            gateway.team_daily_activity.return_value = {
                "results": [{"date": f"{month}-01", "metrics": {"spend": spend}}]
            }
            client.force_login(user)

            response = client.get(
                reverse("ai_gateway:usage", kwargs={"uuid": team.project.uuid}),
                {"month": month},
            )

        assert response.context["overview_data"]["budget_alert_threshold"] is None
        assertNotContains(response, 'class="moj-ticket-panel app-usage-budget-banner"')

    @pytest.mark.parametrize("month", ["2026-01", "not-a-month", "2025-12", None])
    def test_selects_valid_month_or_defaults_to_current_available_month(
        self, client, user, team, month
    ):
        service = create_autospec(UsageService, instance=True)
        service.__enter__.return_value = service
        service.__exit__.return_value = False
        service.get_usage_month_choices.return_value = [date(2026, 1, 1)]
        service.get_usage.return_value = {
            "overview_data": {"has_usage": True},
            "key_data": {"has_usage": True},
            "model_data": {"has_usage": True},
        }
        query = {"month": month} if month is not None else None
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(reverse("ai_gateway:usage", args=[team.project.uuid]), query)

        assert response.status_code == 200
        assert response.context["selected_month"] == date(2026, 1, 1)
        service.get_usage.assert_called_once_with(date(2026, 1, 1))

    def test_renders_for_member(self, client, user, project):
        client.force_login(user)
        response = client.get(reverse("ai_gateway:usage", args=[project.uuid]))

        assert response.status_code == 200
        assert "ai_gateway/usage.html" in [t.name for t in response.templates]
        assertContains(response, '<h2 class="govuk-heading-m">Usage</h2>', html=True)

    def test_renders_sidebar_navigation_links(self, client, user, project):
        client.force_login(user)
        response = client.get(reverse("ai_gateway:usage", args=[project.uuid]))

        usage_url = reverse("ai_gateway:usage", args=[project.uuid])
        keys_url = reverse("ai_gateway:key_list", args=[project.uuid])

        assertContains(response, f'href="{usage_url}"')
        assertContains(response, f'href="{keys_url}"')

    def test_non_member_gets_404(self, client, non_project_user, project):
        client.force_login(non_project_user)
        response = client.get(reverse("ai_gateway:usage", args=[project.uuid]))

        assert response.status_code == 404

    def test_superuser_can_view_usage_without_membership(self, client, superuser, project):
        client.force_login(superuser)

        response = client.get(reverse("ai_gateway:usage", args=[project.uuid]))

        assert response.status_code == 200

    def _mock_service_with_no_spend(self):
        service = create_autospec(UsageService, instance=True)
        service.__enter__.return_value = service
        service.__exit__.return_value = False
        service.get_usage_month_choices.return_value = [date(2026, 1, 1)]
        service.get_usage.return_value = {
            "overview_data": {"has_usage": False},
            "key_data": {"has_usage": False},
            "model_data": {"has_usage": False},
        }
        return service

    def test_show_no_usage(self, client, user, team_without_key):
        service = self._mock_service_with_no_spend()
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(
                reverse("ai_gateway:usage", args=[team_without_key.project.uuid])
            )

        assertContains(response, "This project has no recorded AI Gateway spend")

    def _mock_service_with_daily_spend(self):
        daily = [{"label": str(day), "spend": 1.0, "requests": day} for day in range(1, 14)]
        service = create_autospec(UsageService, instance=True)
        service.__enter__.return_value = service
        service.__exit__.return_value = False
        service.get_usage_month_choices.return_value = [date(2026, 1, 1)]
        service.get_usage.return_value = {
            "overview_data": {
                "has_usage": True,
                "daily_spend": daily,
                "daily_spend_preview": daily[:10],
                "daily_show_all": {"shown": 10, "total": 13, "url": "?daily=all"},
            },
            "key_data": {"has_usage": False},
            "model_data": {"has_usage": False},
        }
        return service

    def test_daily_table_shows_truncation_note_by_default(self, client, user, team):
        service = self._mock_service_with_daily_spend()
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(reverse("ai_gateway:usage", args=[team.project.uuid]))

        assertContains(response, "Showing 10 of 13 days")

    def test_show_all_days_expands_table_and_hides_truncation_note(self, client, user, team):
        service = self._mock_service_with_daily_spend()
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(
                reverse("ai_gateway:usage", args=[team.project.uuid]), {"daily": "all"}
            )

        assertNotContains(response, "Showing 10 of 13 days")

    def test_show_all_days_htmx_returns_table_fragment_only(self, client, user, team):
        service = self._mock_service_with_daily_spend()
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(
                reverse("ai_gateway:usage", args=[team.project.uuid]),
                {"daily": "all"},
                headers={"HX-Request": "true"},
            )

        assert response.status_code == 200
        assertTemplateUsed(response, "includes/ai_gateway/_usage_spend_table.html")
        assertTemplateNotUsed(response, "ai_gateway/usage.html")
        assertNotContains(response, "Showing 10 of 13 days")
        assertContains(response, ">13</td>")
        assertNotContains(response, "data-chart-metric=")

    def test_gateway_error_shows_message_without_500(self, client, user, team):
        service = create_autospec(UsageService, instance=True)
        service.__enter__.return_value = service
        service.__exit__.return_value = False
        service.get_usage_month_choices.return_value = [date(2026, 1, 1)]
        service.get_usage.side_effect = AIGatewayAPIError(503, "gateway unavailable")
        with patch("ai_gateway.services.UsageService.from_settings", return_value=service):
            client.force_login(user)
            response = client.get(reverse("ai_gateway:usage", args=[team.project.uuid]))

        assert response.status_code == 200
        assertContains(response, "Could not load usage data")


class TestAICostUsageCalculatorView:
    @pytest.mark.parametrize(
        "field_name", ["input_tokens", "output_tokens", "requests_per_period"]
    )
    def test_oversized_estimate_shows_validation_error_instead_of_server_error(
        self, client, user, key_service, field_name
    ):
        key_service.list_public_models.return_value = self.CALCULATOR_MODELS
        data = {
            "usage_period": "monthly",
            "models-TOTAL_FORMS": "1",
            "models-INITIAL_FORMS": "0",
            "models-0-provider": "OpenAI",
            "models-0-model": "gpt-4",
            "models-0-input_tokens": "1000",
            "models-0-output_tokens": "500",
            "models-0-requests_per_period": "100",
            f"models-0-{field_name}": "9" * 310,
        }
        client.force_login(user)

        response = client.post(reverse("ai_cost_usage_calculator"), data=data)

        assert response.status_code == 200
        assert "estimate_result" not in response.context
        assert response.context["formset_has_errors"] is True
        assert response.context["error_summary_items"] == [
            {
                "href": "#models-usage-rates",
                "message": (
                    "The estimated cost is too large to calculate. "
                    "Enter smaller token or request values."
                ),
            }
        ]
        assertContains(response, "Enter smaller token or request values")

    CALCULATOR_MODELS = [
        {
            "model_name": "gpt-4",
            "display_name": "GPT-4",
            "provider": "OpenAI",
            "input_cost_per_million": 30.0,
            "output_cost_per_million": 60.0,
        },
        {
            "model_name": "claude-3",
            "display_name": "Claude 3",
            "provider": "Anthropic",
            "input_cost_per_million": 15.0,
            "output_cost_per_million": 75.0,
        },
    ]

    def test_calculator_view_renders(self, client, user, key_service):
        key_service.list_public_models.return_value = self.CALCULATOR_MODELS
        client.force_login(user)

        response = client.get(reverse("ai_cost_usage_calculator"))

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/ai_cost_usage_calculator.html")

    def test_valid_post_renders_estimate(self, client, user, key_service):
        key_service.list_public_models.return_value = self.CALCULATOR_MODELS
        client.force_login(user)

        response = client.post(
            reverse("ai_cost_usage_calculator"),
            data={
                "usage_period": "monthly",
                "models-TOTAL_FORMS": "1",
                "models-INITIAL_FORMS": "0",
                "models-MIN_NUM_FORMS": "0",
                "models-MAX_NUM_FORMS": "1000",
                "models-0-provider": "OpenAI",
                "models-0-model": "gpt-4",
                "models-0-input_tokens": "1000",
                "models-0-output_tokens": "500",
                "models-0-requests_per_period": "100",
            },
        )

        assert response.status_code == 200
        assertContains(response, "Estimated cost")
        assertContains(response, "GPT-4")
        assertContains(response, "6.00")

    def test_multi_row_post_renders_both_models(self, client, user, key_service):
        key_service.list_public_models.return_value = self.CALCULATOR_MODELS
        client.force_login(user)

        response = client.post(
            reverse("ai_cost_usage_calculator"),
            data={
                "usage_period": "monthly",
                "models-TOTAL_FORMS": "2",
                "models-INITIAL_FORMS": "0",
                "models-MIN_NUM_FORMS": "0",
                "models-MAX_NUM_FORMS": "1000",
                "models-0-provider": "OpenAI",
                "models-0-model": "gpt-4",
                "models-0-input_tokens": "1000",
                "models-0-output_tokens": "500",
                "models-0-requests_per_period": "100",
                "models-1-provider": "Anthropic",
                "models-1-model": "claude-3",
                "models-1-input_tokens": "2000",
                "models-1-output_tokens": "1000",
                "models-1-requests_per_period": "10",
            },
        )

        assert response.status_code == 200
        assertContains(response, "Estimated cost")
        assertContains(response, "GPT-4")
        assertContains(response, "Claude 3")
        assertContains(response, "7.05")

    def test_invalid_post_renders_errors(self, client, user, key_service):
        client.force_login(user)

        response = client.post(
            reverse("ai_cost_usage_calculator"),
            data={
                "usage_period": "monthly",
                "models-TOTAL_FORMS": "1",
                "models-INITIAL_FORMS": "0",
                "models-MIN_NUM_FORMS": "0",
                "models-MAX_NUM_FORMS": "1000",
                "models-0-provider": "OpenAI",
                "models-0-model": "",
                "models-0-input_tokens": "1000",
                "models-0-output_tokens": "500",
                "models-0-requests_per_period": "100",
            },
        )

        assert response.status_code == 200
        assertContains(response, "Select a model")
        assertContains(response, "There is a problem")

    def test_htmx_returns_filtered_models(self, client, user, key_service):
        client.force_login(user)

        key_service.list_public_models.return_value = self.CALCULATOR_MODELS
        response = client.get(
            reverse("ai_cost_usage_calculator"),
            {"provider": self.CALCULATOR_MODELS[1]["provider"]},
            HTTP_HX_REQUEST="true",
        )
        content = response.content.decode()

        assert response.status_code == 200
        assert self.CALCULATOR_MODELS[1]["display_name"] in content
        assert self.CALCULATOR_MODELS[0]["display_name"] not in content
