from datetime import timedelta
from unittest.mock import create_autospec, patch

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError

from ai_gateway.client import AIGatewayClient
from ai_gateway.exceptions import AIGatewayAPIError
from ai_gateway.models import Key, Team
from ai_gateway.services import KeyService, MetricsService, estimate_costs

PLAINTEXT_KEY = "sk-plaintext-key-value-123456"


@pytest.fixture
def gateway_client():
    """An autospecced AIGatewayClient with default successful responses."""
    client = create_autospec(AIGatewayClient, instance=True)
    client.create_team.return_value = "team-xyz"
    client.generate_key.return_value = {"key": PLAINTEXT_KEY, "token": "tok-1"}
    client.regenerate_key.return_value = {
        "key": "sk-regenerated-key-value-9999",
        "token_id": "tok-2",
    }
    client.get_access_group_id.return_value = "ag-default"
    return client


@pytest.fixture(autouse=True)
def clear_django_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize("service_class", [KeyService, MetricsService])
def test_service_factory_closes_configured_client(service_class, gateway_client):
    with (
        patch.object(AIGatewayClient, "from_settings", return_value=gateway_client),
        service_class.from_settings() as service,
    ):
        assert isinstance(service, service_class)

    gateway_client.close.assert_called_once_with()


class TestMaskKey:
    def test_masks_a_long_key(self):
        assert KeyService._mask_key("sk-very-long-secret-1234") == "...1234"

    def test_short_key_is_fully_masked(self):
        assert KeyService._mask_key("1234") == "..."


class TestBuildAlias:
    def test_prefixes_project_uuid_and_slugifies_name(self, project):
        alias = KeyService._build_alias(project, "My Special Key")

        assert alias.startswith(f"{project.uuid}-my-special-key-")

    def test_aliases_are_unique_for_the_same_inputs(self, project):
        first = KeyService._build_alias(project, "same-name")
        second = KeyService._build_alias(project, "same-name")

        assert first != second


class TestKeyServiceListModels:
    def test_list_public_models_applies_configured_exclusions(self, gateway_client, settings):
        settings.AI_GATEWAY_CATALOGUE_EXCLUSIONS = [
            {"field": "region", "pattern": "Global"},
            {
                "field": "litellm_params.ai_aws_account_name",
                "pattern": "digital-prison-reporting-*",
            },
        ]
        gateway_client.list_models_v1_info.return_value = [
            {
                "model_name": "global",
                "litellm_params": {"ai_model_location": "Global"},
                "model_info": {},
            },
            {
                "model_name": "restricted",
                "litellm_params": {
                    "ai_model_location": "United Kingdom",
                    "ai_aws_account_name": "digital-prison-reporting-production",
                },
                "model_info": {},
            },
            {
                "model_name": "shared",
                "litellm_params": {
                    "ai_model_name": "Shared model",
                    "ai_model_location": "United Kingdom",
                    "ai_aws_account_name": "shared-account",
                },
                "model_info": {},
            },
        ]

        with KeyService(gateway_client) as service:
            models = service.list_public_models()

        assert [model["model_name"] for model in models] == ["shared"]
        assert models[0]["display_name"] == "Shared model"
        assert models[0]["region"] == "United Kingdom"

    @pytest.mark.parametrize("multiplier", [None, 1, 1.1])
    @pytest.mark.parametrize("project_scoped", [False, True])
    def test_regional_uplift_applies_to_prices_and_estimates(
        self, project, gateway_client, multiplier, project_scoped
    ):
        gateway_client.list_models_for_access_group.return_value = ["gpt-4"]
        gateway_client.list_models_v1_info.return_value = [
            {
                "model_name": "gpt-4",
                "litellm_params": {},
                "model_info": {
                    "input_cost_per_token": 0.00003,
                    "output_cost_per_token": 0.00006,
                    "regional_endpoint_uplift_multiplier": multiplier,
                },
            },
        ]

        with KeyService(gateway_client) as service:
            models = (
                service.list_available_models(project)
                if project_scoped
                else service.list_all_models()
            )

        expected_multiplier = 1 if multiplier is None else multiplier
        assert models[0]["input_cost_per_million"] == pytest.approx(30 * expected_multiplier)
        assert models[0]["output_cost_per_million"] == pytest.approx(60 * expected_multiplier)
        result = estimate_costs(
            usage_period="monthly",
            model_rows=[
                {
                    "model": "gpt-4",
                    "input_tokens": 1_000,
                    "output_tokens": 500,
                    "requests_per_period": 100,
                }
            ],
            available_models=models,
        )
        assert result["total_cost"] == pytest.approx(6 * expected_multiplier)

    def test_returns_default_group_models_with_costs(self, project, gateway_client):
        gateway_client.list_models_for_access_group.return_value = ["gpt-4"]
        gateway_client.list_models_v1_info.return_value = [
            {
                "model_name": "gpt-4",
                "litellm_params": {},
                "model_info": {
                    "input_cost_per_token": 0.00003,
                    "output_cost_per_token": 0.00006,
                },
            },
            {
                "model_name": "internal-only",
                "litellm_params": {},
                "model_info": {},
            },
        ]

        with KeyService(gateway_client) as service:
            models = service.list_available_models(project)

        assert [model["model_name"] for model in models] == ["gpt-4"]
        assert models[0]["input_cost_per_million"] == pytest.approx(30.0)
        assert models[0]["output_cost_per_million"] == pytest.approx(60.0)

    def test_enriches_models_with_display_fields(self, project, gateway_client):
        gateway_client.list_models_for_access_group.return_value = ["gpt-4", "bare-model"]
        gateway_client.list_models_v1_info.return_value = [
            {
                "model_name": "gpt-4",
                "litellm_params": {
                    "ai_model_name": "GPT-4",
                    "ai_model_family": "GPT",
                    "ai_model_provider": "OpenAI",
                    "ai_model_location": "United Kingdom",
                    "ai_model_generally_available": True,
                },
                "model_info": {},
            },
            {
                "model_name": "bare-model",
                "litellm_params": {
                    "ai_model_location": "Belgium",
                    "ai_model_generally_available": False,
                },
                "model_info": {},
            },
        ]

        with KeyService(gateway_client) as service:
            models = service.list_available_models(project)

        assert [model["display_name"] for model in models] == ["bare-model", "GPT-4"]
        gpt_model = next(model for model in models if model["model_name"] == "gpt-4")
        bare_model = next(model for model in models if model["model_name"] == "bare-model")

        assert gpt_model["family"] == "GPT"
        assert gpt_model["provider"] == "OpenAI"
        assert gpt_model["generally_available"] is True
        assert gpt_model["region"] == "United Kingdom"
        assert bare_model["generally_available"] is False
        assert bare_model["region"] == "Belgium"

    @pytest.mark.parametrize("model_info", [{}, {"regional_endpoint_uplift_multiplier": 1.1}])
    def test_costs_are_none_when_pricing_is_missing(self, project, gateway_client, model_info):
        gateway_client.list_models_for_access_group.return_value = ["gpt-4"]
        gateway_client.list_models_v1_info.return_value = [
            {
                "model_name": "gpt-4",
                "litellm_params": {},
                "model_info": model_info,
            },
        ]

        with KeyService(gateway_client) as service:
            models = service.list_available_models(project)

        assert models[0]["input_cost_per_million"] is None
        assert models[0]["output_cost_per_million"] is None
        assert models[0]["generally_available"] is None
        assert models[0]["region"] == "Not specified"

    def test_includes_access_group_models_for_a_team(self, project, gateway_client):
        Team.objects.create(project=project, litellm_team_id="team-xyz")
        gateway_client.team_info.return_value = {
            "team_info": {"access_group_models": ["gpt-4", "restricted-model"]}
        }
        gateway_client.list_models_v1_info.return_value = [
            {
                "model_name": "gpt-4",
                "litellm_params": {},
                "model_info": {},
            },
            {
                "model_name": "restricted-model",
                "litellm_params": {},
                "model_info": {},
            },
            {
                "model_name": "other-internal",
                "litellm_params": {},
                "model_info": {},
            },
        ]

        with KeyService(gateway_client) as service:
            models = service.list_available_models(project)

        assert [model["model_name"] for model in models] == ["gpt-4", "restricted-model"]
        gateway_client.team_info.assert_called_once_with("team-xyz")
        gateway_client.list_models_for_access_group.assert_not_called()


class TestKeyServiceCreateKey:
    def test_creates_team_lazily_and_persists_metadata(
        self, project, user, gateway_client, settings
    ):
        settings.DEFAULT_ACCESS_GROUP_NAME = "generally-available-models"
        gateway_client.get_access_group_id.return_value = "ag-default"

        with KeyService(gateway_client) as service:
            plaintext, key_pk = service.create_key(project, "primary-key", ["gpt-4"], user)

        assert plaintext == PLAINTEXT_KEY
        gateway_client.get_access_group_id.assert_called_once_with("generally-available-models")
        gateway_client.create_team.assert_called_once_with(str(project.uuid), ["ag-default"])
        team = Team.objects.get(project=project)
        assert team.litellm_team_id == "team-xyz"

        gateway_client.generate_key.assert_called_once()
        assert gateway_client.generate_key.call_args.args == ("team-xyz",)
        assert gateway_client.generate_key.call_args.kwargs["user_id"] == str(user.oid)
        assert gateway_client.generate_key.call_args.kwargs["models"] == ["gpt-4"]
        alias_sent = gateway_client.generate_key.call_args.kwargs["key_alias"]
        assert alias_sent.startswith(f"{project.uuid}-primary-key-")

        key = Key.objects.get(project=project)
        assert key.name == "primary-key"
        assert key.pk == key_pk
        assert key.litellm_alias == alias_sent
        assert key.litellm_secret == PLAINTEXT_KEY
        assert key.litellm_token == "tok-1"
        assert key.masked_key != PLAINTEXT_KEY
        assert PLAINTEXT_KEY not in key.masked_key
        assert key.models == ["gpt-4"]
        assert key.created_by == user
        gateway_client.close.assert_called_once()

    def test_reuses_existing_team(self, project, user, gateway_client):
        Team.objects.create(project=project, litellm_team_id="existing-team")

        with KeyService(gateway_client) as service:
            service.create_key(project, "primary-key", ["gpt-4"], user)

        gateway_client.create_team.assert_not_called()
        gateway_client.generate_key.assert_called_once()
        assert gateway_client.generate_key.call_args.args == ("existing-team",)
        assert gateway_client.generate_key.call_args.kwargs["user_id"] == str(user.oid)
        assert gateway_client.generate_key.call_args.kwargs["key_alias"].startswith(
            f"{project.uuid}-primary-key-"
        )

    def test_slugifies_name_for_gateway_alias(self, project, user, gateway_client):
        with KeyService(gateway_client) as service:
            service.create_key(project, "My Special Key", ["gpt-4"], user)

        alias_sent = gateway_client.generate_key.call_args.kwargs["key_alias"]
        assert alias_sent.startswith(f"{project.uuid}-my-special-key-")

        key = Key.objects.get(project=project)
        assert key.name == "My Special Key"
        assert key.litellm_alias == alias_sent

    def test_gateway_error_propagates_and_stores_no_key(self, project, user, gateway_client):
        gateway_client.generate_key.side_effect = AIGatewayAPIError(500, "boom")

        with pytest.raises(AIGatewayAPIError), KeyService(gateway_client) as service:
            service.create_key(project, "primary-key", ["gpt-4"], user)

        assert not Key.objects.filter(project=project).exists()
        gateway_client.close.assert_called_once()


class TestKeyServiceGetModelsForKey:
    def test_uses_cache_for_repeated_lookup(self, gateway_client, key):
        gateway_client.key_info.return_value = {"info": {"models": ["gpt-4"]}}

        with KeyService(gateway_client) as service:
            first = service.get_models_for_key(key)
            second = service.get_models_for_key(key)

        assert first == ["gpt-4"]
        assert second == ["gpt-4"]
        gateway_client.key_info.assert_called_once_with(key.litellm_secret)

    def test_cache_key_changes_when_key_modified_changes(self, gateway_client, key):
        gateway_client.key_info.side_effect = [
            {"info": {"models": ["gpt-4"]}},
            {"info": {"models": ["claude-3"]}},
        ]

        with KeyService(gateway_client) as service:
            first = service.get_models_for_key(key)

            Key.objects.filter(pk=key.pk).update(modified=key.modified + timedelta(seconds=1))
            key.refresh_from_db(fields=["modified"])

            second = service.get_models_for_key(key)

        assert first == ["gpt-4"]
        assert second == ["claude-3"]
        assert gateway_client.key_info.call_count == 2


class TestKeyServiceUpdateModelsForKey:
    def test_updates_models_and_records_history(self, gateway_client, key, user):
        key.models = ["gpt-4"]
        key.save(update_fields=["models", "modified"])
        original_modified = key.modified

        with KeyService(gateway_client) as service:
            service.update_models_for_key(
                key,
                ["claude-3"],
                changed_by=user,
            )

        gateway_client.update_key_models.assert_called_once_with(key.litellm_token, ["claude-3"])
        key.refresh_from_db(fields=["models", "modified"])
        assert key.modified > original_modified
        assert key.models == ["claude-3"]

        latest_history = key.history.latest()
        previous_history = latest_history.prev_record
        assert latest_history.models == ["claude-3"]
        assert latest_history.history_user == user
        assert latest_history.history_change_reason == "Models changed"
        assert previous_history.models == ["gpt-4"]

    def test_gateway_error_records_no_history(self, gateway_client, key, user):
        key.models = ["gpt-4"]
        key.save(update_fields=["models", "modified"])
        history_count = key.history.count()
        gateway_client.update_key_models.side_effect = AIGatewayAPIError(500, "boom")

        with pytest.raises(AIGatewayAPIError), KeyService(gateway_client) as service:
            service.update_models_for_key(
                key,
                ["claude-3"],
                changed_by=user,
            )

        key.refresh_from_db()
        assert key.models == ["gpt-4"]
        assert key.history.count() == history_count


class TestKeyServiceRegenerateKey:
    def test_regenerates_and_persists_secret_and_mask(self, project, user, gateway_client):
        key = Key.objects.create(
            project=project,
            name="primary-key",
            litellm_alias=f"{project.uuid}-primary-key-seed",
            litellm_secret="sk-old-secret",
            litellm_token="tok-1",
            masked_key="...secret",
            created_by=user,
        )

        with KeyService(gateway_client) as service:
            new_secret = service.regenerate_key(key)

        key.refresh_from_db()
        assert new_secret == "sk-regenerated-key-value-9999"
        assert key.litellm_secret == "sk-regenerated-key-value-9999"
        assert key.litellm_token == "tok-2"
        assert key.masked_key == "...9999"
        gateway_client.regenerate_key.assert_called_once_with("tok-1")

    def test_raises_when_key_row_is_missing(self, project, gateway_client):
        with KeyService(gateway_client) as service, pytest.raises(Key.DoesNotExist):
            service.regenerate_key(
                Key(
                    pk=9999,
                    project=project,
                    name="bad_key",
                    litellm_alias="alias",
                    litellm_secret="sk-1234",
                    litellm_token="bad_token",
                    masked_key="...bad_key",
                    created_by=None,
                )
            )


class TestKeyServiceDeleteKey:
    def test_deletes_gateway_key_and_object(self, gateway_client, key):
        with KeyService(gateway_client) as service:
            service.delete_key(key)

        gateway_client.delete_key.assert_called_once_with(key.litellm_token)
        assert not Key.objects.filter(pk=key.pk).exists()


class TestKeyServiceBulkDeleteKeys:
    def test_delegates_to_client(self, gateway_client):
        keys = ["sk-key-one", "sk-key-two", "sk-key-three"]

        with KeyService(gateway_client) as service:
            service.bulk_delete_keys(keys)

        gateway_client.bulk_delete_keys.assert_called_once_with(keys)

    def test_empty_list(self, gateway_client):
        with KeyService(gateway_client) as service:
            service.bulk_delete_keys([])

        gateway_client.bulk_delete_keys.assert_not_called()

    def test_gateway_error_propagates(self, gateway_client):
        gateway_client.bulk_delete_keys.side_effect = AIGatewayAPIError(500, "boom")

        with pytest.raises(AIGatewayAPIError), KeyService(gateway_client) as service:
            service.bulk_delete_keys(["sk-key-one"])


class TestKeyServiceDeleteTeam:
    def test_delegates_to_client(self, gateway_client):
        with KeyService(gateway_client) as service:
            service.delete_team("team-abc-123")

        gateway_client.delete_team.assert_called_once_with("team-abc-123")

    def test_gateway_error_propagates(self, gateway_client):
        gateway_client.delete_team.side_effect = AIGatewayAPIError(404, "team not found")

        with pytest.raises(AIGatewayAPIError), KeyService(gateway_client) as service:
            service.delete_team("team-abc-123")


class TestKeyServiceAllowedModelNames:
    def test_reads_access_group_models_for_a_team(self, project, gateway_client):
        Team.objects.create(project=project, litellm_team_id="team-xyz")
        gateway_client.team_info.return_value = {
            "team_info": {"access_group_models": ["gpt-4", "restricted-model"]}
        }

        with KeyService(gateway_client) as service:
            assert service._allowed_model_names(project) == {"gpt-4", "restricted-model"}

        gateway_client.list_models_for_access_group.assert_not_called()

    def test_reads_default_group_models_without_a_team(self, project, gateway_client, settings):
        settings.DEFAULT_ACCESS_GROUP_NAME = "generally-available-models"
        gateway_client.list_models_for_access_group.return_value = ["gpt-4"]

        with KeyService(gateway_client) as service:
            assert service._allowed_model_names(project) == {"gpt-4"}

        gateway_client.list_models_for_access_group.assert_called_once_with(
            "generally-available-models"
        )
        gateway_client.team_info.assert_not_called()


class TestKeyServiceReconcileTeamKeys:
    @pytest.fixture
    def team(self, project):
        """A gateway team whose only allowed model is gpt-4."""
        return Team.objects.create(project=project, litellm_team_id="team-xyz")

    @pytest.fixture
    def gpt4_only_client(self, gateway_client):
        """A client where gpt-4 is the sole allowed model for the team."""
        gateway_client.team_info.return_value = {"team_info": {"access_group_models": ["gpt-4"]}}
        return gateway_client

    def test_prunes_models_no_longer_allowed(self, team, gpt4_only_client):
        gpt4_only_client.list_team_keys.return_value = [
            {"token": "hash-1", "key_alias": "alias-1", "models": ["gpt-4", "restricted-model"]},
        ]

        with KeyService(gpt4_only_client) as service:
            updated, failed = service.reconcile_team_keys_to_allowed_models(team)

        gpt4_only_client.update_key_models.assert_called_once_with("hash-1", ["gpt-4"])
        assert updated == ["alias-1"]
        assert failed == []

    def test_leaves_allowed_only_keys_untouched(self, team, gpt4_only_client):
        gpt4_only_client.list_team_keys.return_value = [
            {"token": "hash-1", "key_alias": "alias-1", "models": ["gpt-4"]},
        ]

        with KeyService(gpt4_only_client) as service:
            updated, _failed = service.reconcile_team_keys_to_allowed_models(team)

        gpt4_only_client.update_key_models.assert_not_called()
        assert updated == []

    def test_sends_sentinel_when_all_models_pruned(self, team, gpt4_only_client):
        gpt4_only_client.list_team_keys.return_value = [
            {"token": "hash-1", "key_alias": "alias-1", "models": ["restricted-model"]},
        ]

        with KeyService(gpt4_only_client) as service:
            updated, _failed = service.reconcile_team_keys_to_allowed_models(team)

        gpt4_only_client.update_key_models.assert_called_once_with("hash-1", ["no-default-models"])
        assert updated == ["alias-1"]

    def test_best_effort_records_failures_and_continues(self, team, gpt4_only_client):
        gpt4_only_client.list_team_keys.return_value = [
            {"token": "hash-1", "key_alias": "alias-1", "models": ["restricted-model"]},
            {"token": "hash-2", "key_alias": "alias-2", "models": ["restricted-model"]},
        ]
        gpt4_only_client.update_key_models.side_effect = [AIGatewayAPIError(500, "boom"), None]

        with KeyService(gpt4_only_client) as service:
            updated, failed = service.reconcile_team_keys_to_allowed_models(team)

        assert failed == ["alias-1"]
        assert updated == ["alias-2"]
        assert gpt4_only_client.update_key_models.call_count == 2

    def test_failed_key_update_is_reported_to_sentry(self, team, gpt4_only_client):
        gpt4_only_client.list_team_keys.return_value = [
            {"token": "hash-1", "key_alias": "alias-1", "models": ["restricted-model"]},
        ]
        error = AIGatewayAPIError(500, "boom")
        gpt4_only_client.update_key_models.side_effect = error

        with (
            patch("ai_gateway.services.sentry_sdk.capture_exception") as capture_exception,
            KeyService(gpt4_only_client) as service,
        ):
            service.reconcile_team_keys_to_allowed_models(team)

        capture_exception.assert_called_once_with(error)

    def test_busts_model_cache_for_updated_key(self, project, user, team, gpt4_only_client):
        db_key = Key.objects.create(
            project=project,
            name="primary-key",
            litellm_alias="alias-1",
            litellm_secret="sk-1",
            litellm_token="hash-1",
            masked_key="...1",
            models=["gpt-4", "restricted-model"],
            created_by=user,
        )
        original_modified = db_key.modified
        gpt4_only_client.list_team_keys.return_value = [
            {"token": "hash-1", "key_alias": "alias-1", "models": ["gpt-4", "restricted-model"]},
        ]

        with KeyService(gpt4_only_client) as service:
            service.reconcile_team_keys_to_allowed_models(team, changed_by=user)

        db_key.refresh_from_db()
        assert db_key.modified > original_modified
        assert db_key.models == ["gpt-4"]

        latest_history = db_key.history.latest()
        assert latest_history.models == ["gpt-4"]
        assert latest_history.history_user == user
        assert latest_history.history_change_reason == (
            "Models reconciled after access group change"
        )


class TestKeyServiceAccessGroups:
    def test_list_access_groups_delegates_to_client(self, gateway_client):
        gateway_client.list_access_groups.return_value = [{"access_group_id": "ag-1"}]

        with KeyService(gateway_client) as service:
            groups = service.list_access_groups()

        assert groups == [{"access_group_id": "ag-1"}]
        gateway_client.list_access_groups.assert_called_once_with()

    def test_get_team_access_group_ids_delegates_to_client(self, gateway_client):
        gateway_client.get_team_access_group_ids.return_value = ["ag-1", "ag-2"]
        team = Team(litellm_team_id="team-abc-123")

        with KeyService(gateway_client) as service:
            ids = service.get_team_access_group_ids(team)

        assert ids == ["ag-1", "ag-2"]
        gateway_client.get_team_access_group_ids.assert_called_once_with("team-abc-123")

    def test_set_team_model_access_updates_groups_and_reconciles_keys(
        self, project, gateway_client
    ):
        team = Team.objects.create(project=project, litellm_team_id="team-abc-123")
        gateway_client.team_info.return_value = {"team_info": {"access_group_models": ["gpt-4"]}}
        gateway_client.list_team_keys.return_value = [
            {"token": "hash-1", "key_alias": "alias-1", "models": ["gpt-4", "restricted-model"]},
        ]

        with KeyService(gateway_client) as service:
            updated, failed = service.set_team_model_access(team, ["ag-1", "ag-2"])

        gateway_client.update_team_access_groups.assert_called_once_with(
            "team-abc-123", ["ag-1", "ag-2"]
        )
        gateway_client.update_key_models.assert_called_once_with("hash-1", ["gpt-4"])
        assert updated == ["alias-1"]
        assert failed == []

    @pytest.mark.parametrize(
        "access_group_ids",
        [["open-ai-models-id"], ["open-ai-models-id", "some-other-access-group-id"]],
    )
    def test_adding_open_ai_access_group_enables_logging(
        self, project, gateway_client, access_group_ids
    ):
        team = Team.objects.create(project=project, litellm_team_id="team-with-openai-access")

        gateway_client.get_access_group_id.return_value = "open-ai-models-id"
        gateway_client.get_team_callbacks.return_value = {
            "data": {"success_callbacks": [], "failure_callbacks": []}
        }
        with KeyService(gateway_client) as service:
            service.set_team_model_access(team=team, access_group_ids=access_group_ids)

        gateway_client.enable_team_logging.assert_called_once_with(
            team_id="team-with-openai-access"
        )
        gateway_client.disable_team_logging.assert_not_called()

    @pytest.mark.parametrize(
        "callbacks",
        [
            {"success_callbacks": ["s3_v2"], "failure_callbacks": []},
            {"success_callbacks": ["s3_v2"], "failure_callbacks": ["s3_v2"]},
        ],
    )
    def test_adding_open_ai_access_group_does_not_enable_logging_if_already_enabled(
        self, project, gateway_client, callbacks
    ):
        team = Team.objects.create(project=project, litellm_team_id="team-with-openai-access")

        gateway_client.get_access_group_id.return_value = "open-ai-models-id"
        gateway_client.get_team_callbacks.return_value = {"data": callbacks}
        with KeyService(gateway_client) as service:
            service.set_team_model_access(team=team, access_group_ids=["open-ai-models-id"])

        gateway_client.enable_team_logging.assert_not_called()
        gateway_client.disable_team_logging.assert_not_called()

    @pytest.mark.parametrize(
        "callbacks",
        [
            {"success_callbacks": ["s3_v2"], "failure_callbacks": []},
            {"success_callbacks": ["s3_v2"], "failure_callbacks": ["s3_v2"]},
        ],
    )
    def test_removing_open_ai_access_group_disables_logging(
        self, project, gateway_client, callbacks
    ):
        team = Team.objects.create(project=project, litellm_team_id="team-without-openai-access")

        gateway_client.get_team_callbacks.return_value = {"data": callbacks}
        with KeyService(gateway_client) as service:
            service.set_team_model_access(
                team=team, access_group_ids=["some-other-access-group-id"]
            )

        gateway_client.enable_team_logging.assert_not_called()
        gateway_client.disable_team_logging.assert_called_once_with(
            team_id="team-without-openai-access"
        )

    def test_team_without_open_ai_access_group_logging_not_enabled(self, project, gateway_client):
        team = Team.objects.create(project=project, litellm_team_id="team-without-openai-access")

        gateway_client.get_team_callbacks.return_value = {
            "data": {"success_callbacks": [], "failure_callbacks": []}
        }
        with KeyService(gateway_client) as service:
            service.set_team_model_access(
                team=team, access_group_ids=["some-other-access-group-id"]
            )

        gateway_client.enable_team_logging.assert_not_called()
        gateway_client.disable_team_logging.assert_not_called()

    def test_openai_models_access_group_not_found(self, project, gateway_client):
        team = Team.objects.create(project=project, litellm_team_id="team-no-openai-access")

        gateway_client.get_access_group_id.side_effect = AIGatewayAPIError(404, "Not Found")
        with KeyService(gateway_client) as service:
            service.set_team_model_access(
                team=team, access_group_ids=["some-other-access-group-id"]
            )

        gateway_client.enable_team_logging.assert_not_called()
        gateway_client.disable_team_logging.assert_not_called()


class TestEstimateCosts:
    @pytest.mark.parametrize(
        "field_name", ["input_tokens", "output_tokens", "requests_per_period"]
    )
    def test_rejects_integer_conversion_overflow(self, field_name):
        row = {**self.MODEL_ROWS[0], field_name: 10**309}

        with pytest.raises(ValidationError, match="Enter smaller token or request values"):
            estimate_costs(
                usage_period="monthly", model_rows=[row], available_models=self.AVAILABLE_MODELS
            )

    @pytest.mark.parametrize("price", [float("inf"), float("nan")])
    def test_rejects_non_finite_estimates(self, price):
        models = [{**self.AVAILABLE_MODELS[0], "input_cost_per_million": price}]

        with pytest.raises(ValidationError, match="Enter smaller token or request values"):
            estimate_costs(
                usage_period="monthly", model_rows=[self.MODEL_ROWS[0]], available_models=models
            )

    AVAILABLE_MODELS = [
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

    MODEL_ROWS = [
        {
            "model": "gpt-4",
            "input_tokens": 1_000,
            "output_tokens": 500,
            "requests_per_period": 100,
        },
        {
            "model": "claude-3",
            "input_tokens": 2_000,
            "output_tokens": 1_000,
            "requests_per_period": 10,
        },
    ]

    def test_single_row(self):
        result = estimate_costs(
            usage_period="monthly",
            model_rows=[self.MODEL_ROWS[0]],
            available_models=self.AVAILABLE_MODELS,
        )

        # GPT-4:
        # Input:  30 / 1,000,000 × 1,000 = $0.030
        # Output: 60 / 1,000,000 ×   500 = $0.030
        # Per request = $0.060
        # 100 requests = $6.00

        assert result["rows"][0]["model_name"] == "GPT-4"
        assert result["rows"][0]["provider"] == "OpenAI"
        assert result["rows"][0]["per_request_cost"] == 0.06
        assert result["rows"][0]["cost"] == 6.0

        assert result["usage_period"] == "monthly"
        assert result["total_per_request"] == 0.060
        assert result["total_cost"] == 6.00

    def test_sums_each_model_row(self):
        result = estimate_costs(
            usage_period="monthly",
            model_rows=self.MODEL_ROWS,
            available_models=self.AVAILABLE_MODELS,
        )

        # GPT-4:
        # Input:  30 / 1,000,000 × 1,000 = $0.030
        # Output: 60 / 1,000,000 ×   500 = $0.030
        # Per request = $0.060
        # 100 requests = $6.00
        # Claude 3:
        # Input:  15 / 1,000,000 × 2,000 = $0.030
        # Output: 75 / 1,000,000 × 1,000 = $0.075
        # Per request = $0.105
        # 10 requests = $1.05

        # Total per request = $0.060 + $0.105 = $0.165
        # Total monthly cost = $6.00 + $1.05 = $7.05

        assert result["usage_period"] == "monthly"
        assert result["total_per_request"] == 0.165
        assert result["total_cost"] == 7.05

        assert len(result["rows"]) == 2

        assert result["rows"][0]["model_name"] == "GPT-4"
        assert result["rows"][0]["provider"] == "OpenAI"
        assert result["rows"][0]["per_request_cost"] == 0.06
        assert result["rows"][0]["cost"] == 6.0

        assert result["rows"][1]["model_name"] == "Claude 3"
        assert result["rows"][1]["provider"] == "Anthropic"
        assert result["rows"][1]["per_request_cost"] == 0.105
        assert result["rows"][1]["cost"] == 1.05

    def test_returns_zero_cost_when_pricing_is_missing(self):
        models = [
            {
                **self.AVAILABLE_MODELS[0],
                "input_cost_per_million": None,
                "output_cost_per_million": None,
            }
        ]

        result = estimate_costs(
            usage_period="monthly",
            model_rows=self.MODEL_ROWS,
            available_models=models,
        )

        assert result["usage_period"] == "monthly"
        assert result["total_cost"] == 0.0
        assert result["total_per_request"] == 0.0
        assert result["rows"][0]["per_request_cost"] == 0

    def test_returns_empty_result_without_rows(self):
        result = estimate_costs(
            usage_period="monthly",
            model_rows=[],
            available_models=self.AVAILABLE_MODELS,
        )

        assert result["usage_period"] == "monthly"
        assert result["total_cost"] == 0.0
        assert result["total_per_request"] == 0.0
        assert result["rows"] == []

    def test_returns_rounded_to_4(self):
        rows = [
            {
                "model": "gpt-4",
                "input_tokens": 100,
                "output_tokens": 50,
                "requests_per_period": 100,
            },
            {
                "model": "claude-3",
                "input_tokens": 200,
                "output_tokens": 100,
                "requests_per_period": 10,
            },
        ]
        # GPT-4:
        # Input:  30 / 1,000,000 × 100 = $0.003
        # Output: 60 / 1,000,000 ×   50 = $0.003
        # Per request = $0.006
        # 100 requests = $0.60
        # Claude 3:
        # Input:  15 / 1,000,000 × 200 = $0.003
        # Output: 75 / 1,000,000 × 100 = $0.0075
        # Per request = $0.0105
        # 10 requests = $0.105

        result = estimate_costs(
            usage_period="monthly",
            model_rows=rows,
            available_models=self.AVAILABLE_MODELS,
        )

        assert result["usage_period"] == "monthly"
        assert result["rows"][0]["model_name"] == "GPT-4"
        assert result["rows"][0]["provider"] == "OpenAI"
        assert result["rows"][0]["per_request_cost"] == 0.006
        assert result["rows"][0]["cost"] == 0.60

        assert result["rows"][1]["model_name"] == "Claude 3"
        assert result["rows"][1]["provider"] == "Anthropic"
        assert result["rows"][1]["per_request_cost"] == 0.0105
        assert result["rows"][1]["cost"] == 0.105
        # 0.60 + 0.105
        assert result["total_cost"] == 0.705
        # 0.006 + 0.0105
        assert result["total_per_request"] == 0.0165
