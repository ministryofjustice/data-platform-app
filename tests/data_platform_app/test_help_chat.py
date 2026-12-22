import re
from unittest.mock import MagicMock, patch

import httpx
import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

GUIDE_URL = "https://user-guide.data-platform.service.justice.gov.uk/"
CACHE_KEY = f"help-chat-guide:{GUIDE_URL}"


@pytest.fixture(autouse=True)
def clear_help_chat_cache():
    cache.delete(CACHE_KEY)


@pytest.fixture
def configured_help_chat(settings):
    settings.HELP_CHAT_GUIDE_URL = GUIDE_URL
    settings.HELP_CHAT_AI_GATEWAY_KEY = "restricted-test-key"
    settings.HELP_CHAT_MODEL = "guide-model"
    settings.AI_GATEWAY_URL = "https://gateway.example"


def guide_response(docs):
    response = MagicMock()
    response.json.return_value = {"docs": docs}
    return response


def completion_response(answer="Use the project dashboard to create a key."):
    response = MagicMock()
    response.json.return_value = {
        "choices": [{"message": {"content": answer}}],
    }
    return response


def test_authenticated_user_gets_guide_grounded_answer(user, configured_help_chat):
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    page = client.get(reverse("landing"))
    form = re.search(rb'<form\b[^>]*\bid="help-chat-form"[^>]*>(.*?)</form>', page.content, re.S)
    assert form is not None
    token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', form[1])
    assert token is not None

    index = guide_response(
        {
            "1": {
                "title": "Managing API keys",
                "content": "Create an API key from the project dashboard.",
                "url": "/managing-projects/",
            },
            "2": {
                "title": "Not on the guide host",
                "content": "Create an API key in this other page.",
                "url": "https://example.com/fake/",
            },
        }
    )

    with (
        patch("data_platform_app.help_chat.httpx.get", return_value=index),
        patch(
            "data_platform_app.help_chat.httpx.post",
            return_value=completion_response(),
        ) as gateway_request,
    ):
        response = client.post(
            reverse("help_chat_ask"),
            {
                "csrfmiddlewaretoken": token[1].decode(),
                "question": "How do I create an API key?",
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "answer": "Use the project dashboard to create a key.",
        "sources": [
            {
                "title": "Managing API keys",
                "url": f"{GUIDE_URL}managing-projects/",
            }
        ],
    }
    request_payload = gateway_request.call_args.kwargs
    assert request_payload["headers"]["Authorization"] == "Bearer restricted-test-key"
    assert request_payload["json"]["model"] == "guide-model"
    assert "Create an API key from the project dashboard." in str(
        request_payload["json"]["messages"]
    )


def test_question_without_relevant_guide_content_does_not_call_model(
    client, user, configured_help_chat
):
    client.force_login(user)

    with (
        patch(
            "data_platform_app.help_chat.httpx.get",
            return_value=guide_response(
                {
                    "1": {
                        "title": "Managing projects",
                        "content": "Manage projects and members.",
                        "url": "/managing-projects/",
                    }
                }
            ),
        ),
        patch("data_platform_app.help_chat.httpx.post") as gateway_request,
    ):
        response = client.post(
            reverse("help_chat_ask"),
            {"question": "How do I bake a cake?"},
        )

    assert response.status_code == 200
    assert "could not find information" in response.json()["answer"]
    assert response.json()["sources"][0]["url"] == GUIDE_URL
    gateway_request.assert_not_called()


def test_anonymous_user_is_redirected_to_sign_in(client, configured_help_chat):
    response = client.post(
        reverse("help_chat_ask"),
        {"question": "How do I create an API key?"},
    )

    assert response.status_code == 302
    assert response.url.startswith("/login/")


def test_question_is_required_and_limited_to_500_characters(client, user, configured_help_chat):
    client.force_login(user)

    empty_response = client.post(reverse("help_chat_ask"), {"question": " "})
    too_long_response = client.post(
        reverse("help_chat_ask"),
        {"question": "x" * 501},
    )

    assert empty_response.status_code == 400
    assert too_long_response.status_code == 400


def test_gateway_failure_returns_a_friendly_error(client, user, configured_help_chat):
    client.force_login(user)
    index = guide_response(
        {
            "1": {
                "title": "Managing API keys",
                "content": "Create an API key from the project dashboard.",
                "url": "/managing-projects/",
            }
        }
    )
    gateway_error = httpx.ConnectError("unavailable")

    with (
        patch("data_platform_app.help_chat.httpx.get", return_value=index),
        patch("data_platform_app.help_chat.httpx.post", side_effect=gateway_error),
    ):
        response = client.post(
            reverse("help_chat_ask"),
            {"question": "How do I create an API key?"},
        )

    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["error"]
