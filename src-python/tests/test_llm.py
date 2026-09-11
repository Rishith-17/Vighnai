"""
Tests for AWS Bedrock LLM client with mocked boto3 responses.
"""

from unittest.mock import patch, MagicMock

import pytest

from app.llm_client import (
    LLMClient,
    ConversationContext,
    Message,
    get_system_prompt,
    SYSTEM_PROMPTS,
)
from app.config import settings


@pytest.fixture
def mock_bedrock():
    """Create a mock boto3 bedrock-runtime client."""
    with patch("boto3.client") as mock_client_factory:
        mock_client = MagicMock()
        mock_client_factory.return_value = mock_client
        yield mock_client


@pytest.fixture
def llm(mock_bedrock):
    """Create an LLMClient with mocked boto3 (IAM mode, no API key)."""
    with patch.object(settings, "bedrock_api_key", ""):
        client = LLMClient(
            model_id="anthropic.claude-3-haiku-20240307-v1:0",
            region="us-east-1",
            aws_access_key_id="fake-key",
            aws_secret_access_key="fake-secret",
        )
    client._client = mock_bedrock
    return client


# ── ConversationContext Tests ──


class TestConversationContext:
    def test_add_messages(self):
        ctx = ConversationContext(system_prompt="You are helpful.")
        ctx.add_user_message("Hello")
        ctx.add_assistant_message("Hi there!")

        assert len(ctx.messages) == 2
        assert ctx.messages[0].role == "user"
        assert ctx.messages[0].content == "Hello"
        assert ctx.messages[1].role == "assistant"

    def test_trim_messages(self):
        ctx = ConversationContext(max_messages=4)
        for i in range(10):
            ctx.add_user_message(f"msg {i}")

        assert len(ctx.messages) == 4
        assert ctx.messages[0].content == "msg 6"

    def test_to_bedrock_messages(self):
        ctx = ConversationContext()
        ctx.add_user_message("Hi")
        ctx.add_assistant_message("Hello!")

        bedrock_msgs = ctx.to_bedrock_messages()
        assert bedrock_msgs == [
            {"role": "user", "content": [{"text": "Hi"}]},
            {"role": "assistant", "content": [{"text": "Hello!"}]},
        ]

    def test_clear(self):
        ctx = ConversationContext()
        ctx.add_user_message("test")
        ctx.clear()
        assert len(ctx.messages) == 0


# ── LLMClient Tests ──


class TestLLMClient:
    def test_converse_success(self, llm, mock_bedrock):
        """Test successful converse call."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": "I'd be happy to help you practice English!"}],
                }
            },
            "stopReason": "end_turn",
        }

        messages = [{"role": "user", "content": [{"text": "I want to practice English"}]}]
        result = llm.converse(messages, system_prompt="You are a coach.")

        assert result == "I'd be happy to help you practice English!"
        mock_bedrock.converse.assert_called_once()

        # Verify the call kwargs
        call_kwargs = mock_bedrock.converse.call_args.kwargs
        assert call_kwargs["modelId"] == "anthropic.claude-3-haiku-20240307-v1:0"
        assert call_kwargs["system"] == [{"text": "You are a coach."}]
        assert call_kwargs["messages"] == messages

    def test_converse_without_system_prompt(self, llm, mock_bedrock):
        """Test converse without system prompt."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Response"}],
                }
            },
        }

        messages = [{"role": "user", "content": [{"text": "Hi"}]}]
        llm.converse(messages)

        call_kwargs = mock_bedrock.converse.call_args.kwargs
        assert "system" not in call_kwargs

    def test_converse_multi_content_blocks(self, llm, mock_bedrock):
        """Test response with multiple content blocks."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {"text": "First part."},
                        {"text": "Second part."},
                    ],
                }
            },
        }

        result = llm.converse([{"role": "user", "content": [{"text": "test"}]}])
        assert result == "First part.\nSecond part."

    def test_chat_method(self, llm, mock_bedrock):
        """Test the high-level chat method."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": "That's interesting! Tell me more."}],
                }
            },
        }

        ctx = ConversationContext(system_prompt="Be natural.")
        response = llm.chat(ctx, "I went to the park today.")

        assert response == "That's interesting! Tell me more."
        assert len(ctx.messages) == 2
        assert ctx.messages[0].content == "I went to the park today."
        assert ctx.messages[1].content == "That's interesting! Tell me more."

    def test_single_prompt(self, llm, mock_bedrock):
        """Test one-shot prompt method."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Analysis result here."}],
                }
            },
        }

        result = llm.single_prompt(
            prompt="Analyze this transcript: ...",
            system_prompt="You are an analyzer.",
            max_tokens=2048,
        )

        assert result == "Analysis result here."
        call_kwargs = mock_bedrock.converse.call_args.kwargs
        assert call_kwargs["inferenceConfig"]["maxTokens"] == 2048

    def test_temperature_override(self, llm, mock_bedrock):
        """Test temperature can be overridden per call."""
        mock_bedrock.converse.return_value = {
            "output": {"message": {"role": "assistant", "content": [{"text": "ok"}]}},
        }

        llm.converse(
            [{"role": "user", "content": [{"text": "hi"}]}],
            temperature=0.2,
        )

        call_kwargs = mock_bedrock.converse.call_args.kwargs
        assert call_kwargs["inferenceConfig"]["temperature"] == 0.2


# ── Prompt Template Tests ──


class TestPromptTemplates:
    def test_get_conversation_prompt(self):
        prompt = get_system_prompt(
            "conversation",
            english_level="intermediate",
            name="Rishi",
            interests="technology, AI",
            topic="Work",
        )
        assert "Rishi" in prompt
        assert "intermediate" in prompt
        assert "technology, AI" in prompt

    def test_get_interview_prompt(self):
        prompt = get_system_prompt(
            "interview",
            target_role="Software Engineer",
            education="Computer Science",
            career_goal="Full-stack developer",
            phase="behavioral",
        )
        assert "Software Engineer" in prompt
        assert "behavioral" in prompt

    def test_get_confidence_prompt(self):
        prompt = get_system_prompt("confidence")
        assert "filler words" in prompt.lower() or "Filler" in prompt

    def test_all_templates_exist(self):
        expected_keys = ["conversation", "interview", "confidence", "session_analysis", "coach_decision"]
        for key in expected_keys:
            assert key in SYSTEM_PROMPTS

    def test_unknown_mode_returns_empty(self):
        prompt = get_system_prompt("nonexistent_mode")
        assert prompt == ""
