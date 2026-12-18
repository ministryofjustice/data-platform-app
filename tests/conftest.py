from unittest.mock import create_autospec, patch

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from model_bakery import baker

from ai_gateway.services import KeyService
from projects.models import ProjectMembership, ProjectMembershipPermission, ProjectPermission
from projects.services import ProjectMembershipNotificationService, ProjectService
from users.models import User


@pytest.fixture
def anonymous_user():
    """An unsaved AnonymousUser instance."""
    from django.contrib.auth.models import AnonymousUser

    return AnonymousUser()


@pytest.fixture
def user(db):
    """A saved User instance with no special permissions."""
    return baker.make("users.User", email="user@example.com")


@pytest.fixture
def superuser(db):
    """A superuser who is not a member of any project."""
    return baker.make(
        "users.User", email="superuser@example.com", is_staff=True, is_superuser=True
    )


@pytest.fixture
def business_unit(db):
    """A business unit instance."""
    return baker.make("projects.BusinessUnit", name="Example Business Unit", code="ebu")


@pytest.fixture
def project(db, user):
    """A project with the test user as an admin member."""
    project = baker.make("projects.Project", name="Example Project", created_by=user, owner=user)
    baker.make("projects.ProjectMembership", project=project, user=user)
    return project


@pytest.fixture
def project_owner(project, grant_project_permission):
    for perm in ProjectPermission:
        grant_project_permission(project, project.owner, perm)
    return project.owner


@pytest.fixture
def project_member(project):
    user = baker.make("users.User", email="project.member@example.com")
    baker.make("projects.ProjectMembership", project=project, user=user)
    return user


@pytest.fixture
def project_member_without_permissions(db, project):
    """A project member with no project-level permissions granted."""
    member = baker.make("users.User")
    baker.make("projects.ProjectMembership", project=project, user=member)
    return member


@pytest.fixture
def grant_project_permission():
    """Factory fixture for granting a project member a specific permission."""

    def _grant_project_permission(project, user, perm):
        membership = ProjectMembership.objects.get(project=project, user=user)
        permission = Permission.objects.get(
            codename=perm.value, content_type__app_label="projects", content_type__model="project"
        )
        ProjectMembershipPermission.objects.get_or_create(
            membership=membership,
            permission=permission,
            defaults={"granted_by": user},
        )

    return _grant_project_permission


@pytest.fixture
def key(db, project, user):
    """An AI Gateway key belonging to the project."""
    return baker.make(
        "ai_gateway.Key",
        project=project,
        litellm_alias="team-xyz-key",
        created_by=user,
    )


@pytest.fixture
def team(db, project, key):
    """A gateway team whose only allowed model is gpt-4."""
    return baker.make("ai_gateway.Team", project=project, litellm_team_id="team-xyz")


@pytest.fixture
def team_without_key(db, project):
    """A gateway team whose only allowed model is gpt-4."""
    return baker.make("ai_gateway.Team", project=project, litellm_team_id="team-abc")


@pytest.fixture
def non_project_user(db):
    """A user who is not part of any project."""

    non_project_user = baker.make("users.User", email="non_project_user@example.com")

    return non_project_user


@pytest.fixture
def key_service():
    """Patch KeyService.from_settings with an autospecced instance used as a context manager."""
    service = create_autospec(KeyService, instance=True)
    service.__enter__.return_value = service
    service.__exit__.return_value = False
    service.list_available_models.return_value = [
        {
            "model_name": "gpt-4",
            "display_name": "GPT-4",
            "family": "GPT",
            "provider": "OpenAI",
            "input_cost_per_million": 30.0,
            "output_cost_per_million": 60.0,
        },
        {
            "model_name": "claude-3",
            "display_name": "Claude 3",
            "family": "Claude",
            "provider": "Anthropic",
            "input_cost_per_million": 15.0,
            "output_cost_per_million": 75.0,
        },
    ]
    service.get_models_for_key.return_value = ["gpt-4"]

    with patch("ai_gateway.services.KeyService.from_settings", return_value=service):
        yield service


@pytest.fixture
def project_membership_notification_service():
    """Patch project notification service construction with an autospecced instance."""
    service = create_autospec(ProjectMembershipNotificationService, instance=True)

    with patch(
        "projects.mixins.ProjectMembershipNotificationService.from_settings", return_value=service
    ):
        yield service


@pytest.fixture
def project_service():
    """Patch ProjectService.from_request with an autospecced context-manager instance."""
    service = create_autospec(ProjectService, instance=True)
    service.__enter__.return_value = service
    service.__exit__.return_value = False

    with patch("projects.views.ProjectService.from_request", return_value=service):
        yield service


@pytest.fixture
def metrics_permission():
    content_type = ContentType.objects.get_for_model(User)
    return Permission.objects.get(
        codename="view_metrics",
        content_type=content_type,
    )
