import re
from unittest.mock import patch

import pytest
from django.http import HttpResponseRedirect
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertTemplateUsed

from ai_gateway.exceptions import AIGatewayAPIError


class TestAuthCallback:
    @pytest.mark.parametrize("error_message", ["state mismatch", "state missing"])
    def test_state_mismatch_shows_recovery_page_without_login(self, error_message, client):
        error = ValueError(error_message)
        with (
            patch("azure_auth.handlers.AuthHandler.get_token_from_flow", side_effect=error),
            patch("data_platform_app.views.sentry_sdk.capture_message") as capture_message,
        ):
            response = client.get(
                reverse("auth_callback"), {"code": "sensitive-code", "state": "old-state"}
            )

        assertTemplateUsed(response, "auth_sign_in_again.html")
        assertContains(
            response, "We could not complete your sign-in. Please try again.", status_code=400
        )
        assertContains(response, f'href="{reverse("login")}"', status_code=400)
        assertNotContains(response, "sensitive-code", status_code=400)
        assertNotContains(response, str(error), status_code=400)
        capture_message.assert_called_once_with("auth_state_mismatch", level="warning")

    def test_successful_callback_preserves_provider_response(self, client):
        redirect = HttpResponseRedirect(reverse("landing"))
        with patch("data_platform_app.views.azure_auth_callback", return_value=redirect):
            response = client.get(reverse("auth_callback"))

        assert response is redirect

    @pytest.mark.parametrize(
        "error",
        [ValueError("Unexpected token error"), RuntimeError("Authentication unavailable")],
    )
    def test_unrelated_errors_are_not_hidden(self, client, error):
        with (
            patch("azure_auth.handlers.AuthHandler.get_token_from_flow", side_effect=error),
            pytest.raises(type(error), match=str(error)),
        ):
            client.get(reverse("auth_callback"))


def _assert_header_logo_links_to(response, expected_href):
    content = response.content.decode()
    pattern = r'<a\s+class="moj-header__link"\s+href="' + re.escape(expected_href) + r'"'
    assert re.search(pattern, content), f"Header logo does not link to {expected_href!r}"


class TestHomeView:
    """Tests for the HomeView at '/'."""

    def test_home_page_renders(self, client):
        response = client.get(reverse("home"))

        assert response.status_code == 200
        assert "home.html" in [t.name for t in response.templates]

    def test_context(self, client):
        response = client.get(reverse("home"))

        assert response.context["show_masthead"] is True
        assert response.context["inverse_header"] is True
        assert "service_navigation_items" in response.context

    def test_get_started_button_links_to_landing(self, client):
        response = client.get(reverse("home"))

        assertContains(response, f'href="{reverse("landing")}">Get started')

    def test_header_links_to_home_on_product_page(self, client):
        response = client.get(reverse("home"))

        _assert_header_logo_links_to(response, reverse("home"))

    def test_footer_has_no_app_only_links_on_product_page(self, client):
        response = client.get(reverse("home"))

        assertNotContains(response, "About Justice Data Platform")

    def test_footer_displays_application_metadata(self, client, settings):
        settings.APPLICATION_VERSION = "v4.1.0"
        settings.COMMIT_SHA = "abc123def456"

        response = client.get(reverse("home"))

        assertContains(response, "Data Platform Application version v4.1.0")
        assertContains(
            response,
            'href="https://github.com/ministryofjustice/data-platform-app/commit/'
            'abc123def456">abc123def456</a>',
        )

    def test_home_page_does_not_show_beta_banner(self, client):
        response = client.get(reverse("home"))

        assertNotContains(response, 'class="govuk-phase-banner govuk-width-container"')


class TestRoadmapView:
    """Tests for the RoadmapView at '/roadmap/'."""

    def test_roadmap_page_renders(self, client):
        response = client.get(reverse("roadmap"))

        assert response.status_code == 200
        assert "roadmap.html" in [t.name for t in response.templates]

    def test_context(self, client):
        response = client.get(reverse("roadmap"))
        assert response.context["show_masthead"] is False
        assert response.context["inverse_header"] is True
        assert "service_navigation_items" in response.context


class TestDataFactoriesView:
    """Tests for the DataFactoriesView at '/data-factories/'."""

    def test_data_factories_page_renders(self, client):
        response = client.get(reverse("data_factories"))

        assert response.status_code == 200
        assert "data_factories.html" in [t.name for t in response.templates]

    def test_context(self, client):
        response = client.get(reverse("data_factories"))
        assert response.context["show_masthead"] is False
        assert response.context["inverse_header"] is True
        assert "service_navigation_items" in response.context


class TestAccessibilityStatementView:
    """Tests for the AccessibilityStatementView at '/accessibility-statement/'."""

    def test_page_renders(self, client):
        response = client.get(reverse("accessibility_statement"))

        assert response.status_code == 200
        assert "accessibility_statement.html" in [t.name for t in response.templates]

    def test_accessible_without_login(self, client):
        response = client.get(reverse("accessibility_statement"))

        assert response.status_code == 200


class TestLandingView:
    """Tests for the login-protected LandingView."""

    def test_redirects_anonymous_user_to_login(self, client):
        response = client.get(reverse("landing"))

        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))

    def test_renders_for_authenticated_user(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assert response.status_code == 200
        assert "landing.html" in [t.name for t in response.templates]

    def test_header_links_to_landing_not_home(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        _assert_header_logo_links_to(response, reverse("landing"))

    def test_footer_links_back_to_product_page(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assertContains(response, f'href="{reverse("home")}">About Justice Data Platform')

    @pytest.mark.skip(reason="Footer link to accessibility statement removed for now")
    def test_footer_links_to_accessibility_statement(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assertContains(
            response,
            f'href="{reverse("accessibility_statement")}">Accessibility',
        )

    def test_top_nav_includes_user_guide_link(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assertContains(
            response,
            'href="https://user-guide.data-platform.service.justice.gov.uk/"',
        )

    def test_links_to_ai_cost_usage_calculator(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assertContains(response, f'href="{reverse("ai_cost_usage_calculator")}"')

    def test_links_to_ai_model_availability(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assertContains(response, "Justice AI Gateway tools")
        assertContains(response, "Browse models available on the Justice AI Gateway")
        assertContains(response, f'href="{reverse("ai_model_availability")}"')

    def test_links_to_find_moj_data(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assertContains(response, 'href="https://find-moj-data.service.justice.gov.uk/"')

    def test_landing_page_shows_beta_banner(self, client, user):
        client.force_login(user)

        response = client.get(reverse("landing"))

        assertContains(response, 'class="govuk-phase-banner govuk-width-container"', count=1)
        assertContains(response, "This is a new service and is still in development.")
        assertContains(response, 'href="https://www.gov.uk/help/beta"')


class TestAICostUsageCalculatorView:
    """Tests for the login-protected AICostUsageCalculatorView."""

    def test_redirects_anonymous_user_to_login(self, client):
        response = client.get(reverse("ai_cost_usage_calculator"))

        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))

    def test_renders_for_authenticated_user(self, client, user, key_service):
        client.force_login(user)

        response = client.get(reverse("ai_cost_usage_calculator"))

        assert response.status_code == 200
        assert "ai_gateway/ai_cost_usage_calculator.html" in [t.name for t in response.templates]


class TestAIModelAvailabilityView:
    @pytest.mark.parametrize("htmx", [False, True])
    def test_uses_public_models_for_results_and_filter_options(
        self, client, user, key_service, htmx
    ):
        key_service.list_public_models.return_value = [
            {
                "model_name": "shared",
                "display_name": "Shared model",
                "provider": "Shared provider",
                "region": "United Kingdom",
            },
        ]
        client.force_login(user)

        response = client.get(reverse("ai_model_availability"), HTTP_HX_REQUEST=str(htmx).lower())

        assert [model["model_name"] for model in response.context["models"]] == ["shared"]
        assert response.context["model_providers"] == ["Shared provider"]
        assert response.context["model_regions"] == ["United Kingdom"]
        assertContains(response, "1 model</strong>")

    def test_redirects_anonymous_user_to_login(self, client):
        response = client.get(reverse("ai_model_availability"))

        assert response.status_code == 302
        assert response.url.startswith(reverse("login"))

    def test_renders_model_catalogue(self, client, user, key_service):
        key_service.list_public_models.return_value = [
            {
                "model_name": "gpt-4",
                "display_name": "GPT-4",
                "provider": "OpenAI",
                "generally_available": True,
                "region": "United Kingdom",
            },
            {
                "model_name": "claude-3",
                "display_name": "Claude 3",
                "provider": "Anthropic",
                "generally_available": False,
                "region": "European Union",
            },
        ]
        client.force_login(user)

        response = client.get(reverse("ai_model_availability"))

        assert response.status_code == 200
        assertContains(response, "AI model availability")
        assertContains(response, "2 models</strong>")
        assertContains(response, "GPT-4")
        assertContains(response, "OpenAI")
        assertContains(response, "Available")
        assertContains(response, "By request")
        assertContains(response, "European Union")
        assertContains(response, 'name="search"')
        assertContains(response, 'name="provider"')
        assertContains(response, 'name="region"')
        assertContains(response, 'data-module="moj-sortable-table"')

    def test_filters_models_by_search_provider_and_region(self, client, user, key_service):
        key_service.list_public_models.return_value = [
            {
                "model_name": "gpt-4",
                "display_name": "GPT-4",
                "provider": "OpenAI",
                "generally_available": True,
                "region": "United Kingdom",
            },
            {
                "model_name": "claude-3",
                "display_name": "Claude 3",
                "provider": "Anthropic",
                "generally_available": False,
                "region": "European Union",
            },
        ]
        client.force_login(user)

        response = client.get(
            reverse("ai_model_availability"),
            {"search": "claude", "provider": "Anthropic", "region": "European Union"},
        )

        assert response.status_code == 200
        assertContains(response, "Claude 3")
        assertContains(response, "1 model</strong>")
        assertNotContains(response, "GPT-4")

    def test_htmx_request_returns_results_fragment(self, client, user, key_service):
        key_service.list_public_models.return_value = [
            {
                "model_name": "gpt-4",
                "display_name": "GPT-4",
                "provider": "OpenAI",
                "generally_available": True,
                "region": "United Kingdom",
            },
        ]
        client.force_login(user)

        response = client.get(
            reverse("ai_model_availability"),
            {"region": "United Kingdom"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200
        assertTemplateUsed(response, "ai_gateway/partials/model-availability-results.html")
        assertContains(response, "GPT-4")
        assertNotContains(response, "AI model availability")

    def test_displays_error_when_gateway_is_unavailable(self, client, user, key_service):
        key_service.list_public_models.side_effect = AIGatewayAPIError(503, "unavailable")
        client.force_login(user)

        with patch("ai_gateway.views.sentry_sdk.capture_exception") as capture_exception:
            response = client.get(reverse("ai_model_availability"))

        assert response.status_code == 200
        assertContains(response, "Model availability is temporarily unavailable")
        assertContains(response, "0 models</strong>")
        capture_exception.assert_called_once()


class TestHealthcheckView:
    """Tests for the healthcheck endpoint at '/healthcheck/'"""

    def test_healthcheck_view(self, client):
        response = client.get(reverse("healthcheck"))

        assert response.status_code == 200
        assert response.content == b"OK"


def test_e2e_login_route_is_not_registered_by_default(client):
    response = client.post("/__e2e__/login/")

    assert response.status_code == 404


@pytest.mark.urls("tests.data_platform_app.e2e_urls")
class TestE2ELoginView:
    def test_only_accepts_post(self, client):
        response = client.get("/__e2e__/login/")

        assert response.status_code == 405

    def test_rejects_invalid_token(self, client, settings):
        settings.E2E_AUTH_TOKEN = "expected-token"

        response = client.post("/__e2e__/login/", HTTP_X_E2E_TOKEN="wrong-token")

        assert response.status_code == 403

    def test_logs_in_only_the_configured_user(self, client, user, settings):
        settings.E2E_AUTH_TOKEN = "expected-token"
        settings.E2E_USER_EMAIL = user.email
        response = client.post(
            "/__e2e__/login/",
            {"email": "different-user@example.com"},
            HTTP_X_E2E_TOKEN="expected-token",
        )

        assert response.status_code == 200
        assert client.session["_auth_user_id"] == str(user.pk)
        assert client.session["_auth_user_backend"] == settings.AUTHENTICATION_BACKENDS[0]
        assert settings.SESSION_COOKIE_NAME in response.cookies

    def test_rejects_unknown_configured_user(self, client, db, settings):
        settings.E2E_AUTH_TOKEN = "expected-token"
        settings.E2E_USER_EMAIL = "missing@example.com"

        response = client.post("/__e2e__/login/", HTTP_X_E2E_TOKEN="expected-token")

        assert response.status_code == 403
