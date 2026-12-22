import sentry_sdk
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.utils.functional import cached_property

from projects.helpers import lowercase_first_char
from projects.models import Project, ProjectPermission
from projects.services import ProjectMembershipNotificationService, ProjectNotificationError

ADD_USER_SESSION_KEY = "project_user_add_selection"
PROJECT_CREATE_SESSION_KEY = "project_create"
USER_BUCKET_SESSION_KEY = "project_create_user_add"


class ProjectAccessMixin:
    """Limit project querysets to memberships, except for superusers."""

    def get_accessible_projects(self, queryset=None):
        if self.request.user.is_superuser:
            return Project.objects.all()

        if queryset is None:
            queryset = Project.objects.all()

        filters = {"memberships__user": self.request.user}
        return queryset.filter(**filters).distinct()


class ProjectUserSelectionSessionMixin:
    def get_project(self):
        return None

    def get_user_bucket_key(self):
        return f"project:{self.get_project().id}"

    def get_selected_members(self):
        session_map = self.request.session.get(ADD_USER_SESSION_KEY, {})
        return list(session_map.get(self.get_user_bucket_key(), []))

    def set_selected_members(self, members):
        session_map = self.request.session.get(ADD_USER_SESSION_KEY, {})
        session_map[self.get_user_bucket_key()] = list(members)
        self.request.session[ADD_USER_SESSION_KEY] = session_map

    def clear_selected_members(self):
        session_map = self.request.session.get(ADD_USER_SESSION_KEY, {})
        session_map.pop(self.get_user_bucket_key(), None)
        self.request.session[ADD_USER_SESSION_KEY] = session_map

    def get_member_oids(self) -> set[str]:
        return {member["oid"] for member in self.get_selected_members()}

    def get_selected_member(self, oid: str) -> dict | None:
        return next(
            (member for member in self.get_selected_members() if member["oid"] == oid), None
        )

    def upsert_selected_member(self, member: dict, editing_oid: str | None = None) -> None:
        """Add ``member``, replacing the entry for ``editing_oid`` if one is given."""
        members = [m for m in self.get_selected_members() if m["oid"] != editing_oid]
        members.append(member)
        self.set_selected_members(members)

    def remove_selected_member(self, oid: str) -> None:
        members = [m for m in self.get_selected_members() if m["oid"] != oid]
        self.set_selected_members(members)

    def get_selected_members_with_permission_labels(self) -> list[dict]:
        """Return selected members with a ``permission_labels`` list for display."""
        labels_by_codename = dict(ProjectPermission.choices)
        return [
            {
                **member,
                "permission_labels": [
                    labels_by_codename[codename]
                    for codename in member.get("permissions", [])
                    if codename in labels_by_codename
                ],
            }
            for member in self.get_selected_members()
        ]


class ExistingProjectMixin(ProjectAccessMixin):
    """Resolve an accessible project from the URL."""

    @cached_property
    def project(self) -> Project:
        return get_object_or_404(
            self.get_accessible_projects(),
            uuid=self.kwargs["uuid"],
        )

    def get_project(self) -> Project:
        return self.project

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        return context


class ProjectPermissionRequiredMixin(PermissionRequiredMixin):
    """Require project-level permissions for the project resolved by get_project().

    Must appear before the View subclass in the MRO, alongside a mixin providing get_project(),
    so has_permission() runs during dispatch() before the view executes.
    """

    def get_permission_denied_message(self):
        permission = ProjectPermission(self.permission_required.split(".")[-1])
        return render_to_string(
            "includes/permission_denied.html",
            {
                "email": self.request.user.email,
                "owner_email": self.project.owner.email,
                "permission": lowercase_first_char(permission.label),
                "project_name": self.project.name,
            },
        )

    def has_permission(self):
        return self.request.user.has_perms(self.get_permission_required(), self.get_project())


class UUIDObjectMixin:
    """Mixin for DetailView subclasses that use UUID as the URL identifier."""

    def get_object(self, queryset=None):
        if queryset is None:
            queryset = self.get_queryset()
        return get_object_or_404(queryset, uuid=self.kwargs["uuid"])


class ProjectLayoutContextMixin:
    active_project_section = None
    active_ai_gateway_section = None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["success_message"] = self.request.session.pop("success_message", None)
        context["active_project_section"] = self.active_project_section
        context["active_ai_gateway_section"] = self.active_ai_gateway_section
        return context


class ProjectMembershipNotificationMixin:
    """Best-effort membership notification helpers for project views."""

    @staticmethod
    def get_notification_service():
        try:
            return ProjectMembershipNotificationService.from_settings()
        except ImproperlyConfigured as error:
            sentry_sdk.capture_exception(error)
            return None

    def send_member_added_notifications(self, *, project, members, added_by) -> None:
        notification_service = self.get_notification_service()
        if notification_service is None:
            return

        for member in members:
            try:
                notification_service.send_member_added_email(
                    project=project,
                    member=member,
                    added_by=added_by,
                )
            except ProjectNotificationError as error:
                sentry_sdk.capture_exception(error)

    def send_member_removed_notification(self, *, project, member, removed_by) -> None:
        notification_service = self.get_notification_service()
        if notification_service is None:
            return

        try:
            notification_service.send_member_removed_email(
                project=project,
                member=member,
                removed_by=removed_by,
            )
        except ProjectNotificationError as error:
            sentry_sdk.capture_exception(error)
