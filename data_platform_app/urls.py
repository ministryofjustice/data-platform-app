"""
URL configuration for data_platform_app project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from azure_auth.views import azure_auth_login, azure_auth_logout
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import ImproperlyConfigured
from django.urls import path
from django.urls.conf import include

from ai_gateway.views import (
    AICostUsageCalculatorView,
    AIModelAvailabilityView,
    MetricsDashboardView,
)
from data_platform_app.views import (
    AccessibilityStatementView,
    DataFactoriesView,
    HomeView,
    LandingView,
    RoadmapView,
    auth_callback,
    e2e_login,
    healthcheck,
)

urlpatterns = [
    path("app/projects/<uuid:uuid>/ai-gateway/", include("ai_gateway.urls")),
    path("app/projects/", include("projects.urls")),
    path("", HomeView.as_view(), name="home"),
    path("roadmap/", RoadmapView.as_view(), name="roadmap"),
    path("data-factories/", DataFactoriesView.as_view(), name="data_factories"),
    path(
        "accessibility-statement/",
        AccessibilityStatementView.as_view(),
        name="accessibility_statement",
    ),
    path("app/", LandingView.as_view(), name="landing"),
    path(
        "app/ai-cost-usage-calculator/",
        AICostUsageCalculatorView.as_view(),
        name="ai_cost_usage_calculator",
    ),
    path(
        "app/ai-model-availability/",
        AIModelAvailabilityView.as_view(),
        name="ai_model_availability",
    ),
    path("app/ai-gateway-metrics/", MetricsDashboardView.as_view(), name="ai_gateway_metrics"),
    path("admin/", admin.site.urls),
    path("healthcheck/", healthcheck, name="healthcheck"),
    path("login/", login_not_required(azure_auth_login), name="login"),
    path("logout/", login_not_required(azure_auth_logout), name="logout"),
    path("sso/callback/", auth_callback, name="auth_callback"),
]

if settings.E2E_AUTH_ENABLED:
    if settings.APP_ENV not in settings.E2E_ENABLED_ENVS:
        raise ImproperlyConfigured(
            f"E2E authentication is not allowed in APP_ENV={settings.APP_ENV!r}."
        )
    if not settings.E2E_AUTH_TOKEN or not settings.E2E_USER_EMAIL:
        raise ImproperlyConfigured("E2E_AUTH_TOKEN and E2E_USER_EMAIL are required.")

    urlpatterns.append(path("__e2e__/login/", e2e_login, name="e2e_login"))

if settings.DEBUG and "debug_toolbar" in settings.INSTALLED_APPS:
    # Third-party
    from debug_toolbar.toolbar import debug_toolbar_urls  # noqa

    urlpatterns += debug_toolbar_urls()
