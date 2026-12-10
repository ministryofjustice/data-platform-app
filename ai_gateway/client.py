"""Client for the LiteLLM AI Gateway management API."""

from __future__ import annotations

from typing import Any, cast

import httpx
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from ai_gateway.exceptions import (
    AIGatewayAPIError,
    AIGatewayTransportError,
)


class AIGatewayClient:
    """Talks to the LiteLLM AI Gateway management API."""

    DEFAULT_TEAM_BUDGET = 500
    DEFAULT_TEAM_BUDGET_DURATION = "monthly"
    DEFAULT_TEAM_TPM_LIMIT = 500_000
    DEFAULT_TEAM_RPM_LIMIT = 100
    DEFAULT_TEAM_ORGANIZATION_NAME = "Ministry of Justice"
    KEY_LIST_PAGE_SIZE = 100

    def __init__(
        self,
        base_url: str,
        master_key: str,
        timeout: float = 10.0,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        """Build a client, optionally with an injected ``httpx.Client`` for testing."""
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(
            base_url=self._base_url,
            headers={"Authorization": f"Bearer {master_key}"},
            timeout=timeout,
        )

    @classmethod
    def from_settings(cls) -> AIGatewayClient:
        """Build a client from ``AI_GATEWAY_URL`` and ``AI_GATEWAY_MASTER_KEY`` settings."""
        if not settings.AI_GATEWAY_URL or not settings.AI_GATEWAY_MASTER_KEY:
            raise ImproperlyConfigured(
                "AI_GATEWAY_URL and AI_GATEWAY_MASTER_KEY must be configured"
            )
        return cls(
            base_url=settings.AI_GATEWAY_URL,
            master_key=settings.AI_GATEWAY_MASTER_KEY,
        )

    def close(self) -> None:
        """Close underlying HTTP resources."""
        self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Send a request and return the parsed JSON body, raising on error responses."""
        try:
            response = self._client.request(method, path, json=json, params=params)
        except httpx.HTTPError as error:
            raise AIGatewayTransportError(str(error)) from error
        if response.is_error:
            raise AIGatewayAPIError(response.status_code, response.text)
        return response.json()

    def list_access_groups(self) -> list[dict[str, Any]]:
        """Return all access groups configured on the gateway."""
        return cast("list[dict[str, Any]]", self._request("GET", "/v1/access_group"))

    def _get_access_group(self, name: str) -> dict[str, Any]:
        """Return the access group whose name matches ``name``.

        Resolves the group by its stable name rather than an environment-specific
        id, and raises if no group or more than one group matches.
        """
        groups = self.list_access_groups()
        matches = [group for group in groups if group.get("access_group_name") == name]
        if not matches:
            raise AIGatewayAPIError(404, f"No access group named {name!r}")
        if len(matches) > 1:
            raise AIGatewayAPIError(409, f"Multiple access groups named {name!r}")
        return matches[0]

    def get_access_group_id(self, name: str) -> str:
        """Return the id of the access group named ``name``."""
        return self._get_access_group(name)["access_group_id"]

    def _get_organization(self, name: str) -> dict[str, Any]:
        """Return the organisation whose alias exactly matches ``name``.

        Resolves by alias and raises if no organisation or more than one
        organisation matches.
        """
        organisations = cast(
            "list[dict[str, Any]]",
            self._request("GET", "/organization/list", params={"org_alias": name}),
        )
        matches = [
            organization
            for organization in organisations
            if organization.get("organization_alias") == name
        ]
        if not matches:
            raise AIGatewayAPIError(404, f"No organisation named {name!r}")
        if len(matches) > 1:
            raise AIGatewayAPIError(409, f"Multiple organisations named {name!r}")
        return matches[0]

    def get_organization_id(self, name: str) -> str:
        """Return the id of the organisation named ``name``."""
        return self._get_organization(name)["organization_id"]

    def list_models_for_access_group(self, name: str) -> list[str]:
        """Return the model names available in the access group named ``name``."""
        return self._get_access_group(name)["access_model_names"]

    def list_models_v1_info(self) -> list[dict[str, Any]]:
        """Return the raw model info from the v1 models endpoint."""
        data = self._request("GET", "/v1/model/info")
        return cast("list[dict[str, Any]]", data.get("data", []))

    def list_model_deprecations(self) -> list[dict[str, Any]]:
        """Return models from all retirement schedule categories."""
        data = self._request("GET", "/v1/model/deprecations")
        models = []
        for category in ("deprecated", "imminent", "upcoming"):
            models.extend(data[category])
        return models

    def create_team(self, team_alias: str, access_group_ids: list[str] | None = None) -> str:
        """Create a team with alias ``team_alias`` and return its generated team id."""
        organization_id = self.get_organization_id(self.DEFAULT_TEAM_ORGANIZATION_NAME)
        post_data = {
            "team_alias": team_alias,
            "max_budget": self.DEFAULT_TEAM_BUDGET,
            "budget_duration": self.DEFAULT_TEAM_BUDGET_DURATION,
            "tpm_limit": self.DEFAULT_TEAM_TPM_LIMIT,
            "rpm_limit": self.DEFAULT_TEAM_RPM_LIMIT,
            "models": ["no-default-models"],
            "organization_id": organization_id,
        }
        if access_group_ids is not None:
            post_data["access_group_ids"] = access_group_ids

        data = self._request(
            "POST",
            "/team/new",
            json=post_data,
        )
        return data["team_id"]

    def delete_team(self, team_id: str) -> None:
        """Delete the team identified by ``team_id``."""
        self._request("POST", "/team/delete", json={"team_ids": [team_id]})

    def generate_key(
        self,
        team_id: str,
        user_id: str,
        key_alias: str | None = None,
        models: list[str] | None = None,
    ) -> dict[str, Any]:
        """Generate a virtual key for ``team_id`` by a given user ``user_id`` and return
        the gateway response.

        ``key_alias`` tags the key so it can be managed later (for example deleted
        by alias) without the plaintext. ``models`` scopes the key to the given
        model ids; when omitted the gateway applies its default access.
        """
        payload: dict[str, Any] = {"team_id": team_id, "user_id": user_id}
        if key_alias is not None:
            payload["key_alias"] = key_alias
        if models is not None:
            payload["models"] = models
        return self._request("POST", "/key/generate", json=payload)

    def regenerate_key(self, key: str) -> dict[str, Any]:
        """Rotate ``key`` and return the new key string."""
        return self._request("POST", f"/key/{key}/regenerate")

    def delete_key(self, key: str) -> None:
        """Delete the virtual key ``key``."""
        self._request("POST", "/key/delete", json={"keys": [key]})

    def bulk_delete_keys(self, keys: list[str]) -> None:
        """Delete the virtual keys ``keys``."""
        self._request("POST", "/key/delete", json={"keys": keys})

    def key_info(self, key: str) -> dict[str, Any]:
        """Return metadata about the virtual key ``key``."""
        return self._request("GET", "/key/info", params={"key": key})

    def team_info(self, team_id: str) -> dict[str, Any]:
        """Return metadata about the team identified by ``team_id``, including its budget."""
        return self._request("GET", "/team/info", params={"team_id": team_id})

    def team_daily_activity(self, team_id: str, start_date: str, end_date: str) -> dict[str, Any]:
        """Return per-day spend for ``team_id`` between ``start_date`` and ``end_date``.

        Dates are ``YYYY-MM-DD`` strings, inclusive. The response contains a
        ``results`` list with one entry per day, each carrying total ``metrics``
        (including ``spend``) and a ``breakdown`` of spend by ``api_keys`` and
        ``models`` for that day. Results from all pages are combined; gateway
        pagination metadata is omitted from the returned dictionary.
        """
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._request(
                "GET",
                "/team/daily/activity",
                params={
                    "team_ids": team_id,
                    "start_date": start_date,
                    "end_date": end_date,
                    "page_size": 31,
                    "page": page,
                },
            )
            results.extend(data.get("results", []))
            if page >= data.get("metadata", {}).get("total_pages", 1):
                break
            page += 1
        return {"results": results}

    def team_daily_activity_aggregated(
        self, team_ids: list[str], start_date: str, end_date: str
    ) -> dict[str, Any]:
        """Return aggregated daily activity for the specified teams and inclusive dates."""
        if not team_ids:
            raise ValueError("A non-empty list of valid team IDs is required")
        return cast(
            "dict[str, Any]",
            self._request(
                "GET",
                "/team/daily/activity/aggregated",
                params={
                    "team_ids": ",".join(team_ids),
                    "start_date": start_date,
                    "end_date": end_date,
                },
            ),
        )

    def list_team_keys(self, team_id: str) -> list[dict[str, Any]]:
        """Return the full key objects belonging to team ``team_id``.

        Pages through ``/key/list`` requesting full objects so each entry
        carries its ``models`` list, used to reconcile keys after an
        access-group change.
        """
        keys: list[dict[str, Any]] = []
        page = 1
        total_pages = 1
        while page <= total_pages:
            data = self._request(
                "GET",
                "/key/list",
                params={
                    "team_id": team_id,
                    "return_full_object": True,
                    "size": self.KEY_LIST_PAGE_SIZE,
                    "page": page,
                },
            )
            keys.extend(data.get("keys", []))
            total_pages = data.get("total_pages", 1)
            page += 1
        return keys

    def update_key_models(self, key: str, models: list[str]) -> None:
        """Replace the models the virtual key ``key`` is allowed to call."""
        self._request("POST", "/key/update", json={"key": key, "models": models})

    def update_key_user_id(self, key: str, user_id: str) -> None:
        """Set the owner user id for the virtual key ``key``."""
        self._request("POST", "/key/update", json={"key": key, "user_id": user_id})

    def get_team_access_group_ids(self, team_id: str) -> list[str]:
        """Return the ids of the access groups assigned to team ``team_id``."""
        data = self.team_info(team_id)
        return data.get("team_info", {}).get("access_group_ids") or []

    def update_team_access_groups(self, team_id: str, access_group_ids: list[str]) -> None:
        """Replace the access groups assigned to team ``team_id``."""
        self._request(
            "POST",
            "/team/update",
            json={"team_id": team_id, "access_group_ids": access_group_ids},
        )

    def enable_team_logging(self, team_id: str) -> None:
        """Enable S3 logging for the team ``team_id``."""
        self._request(
            "POST",
            f"/team/{team_id}/callback",
            json={
                "callback_name": "s3_v2",
                "callback_type": "success",
                "callback_vars": {},
            },
        )

    def disable_team_logging(self, team_id: str) -> None:
        """Disable logging for the team ``team_id``."""
        self._request("POST", f"/team/{team_id}/disable_logging")

    def get_team_callbacks(self, team_id: str) -> list[dict[str, Any]]:
        """Return the callbacks configured for the given team."""
        return self._request("GET", f"/team/{team_id}/callback")
