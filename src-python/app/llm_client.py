"""
AWS Bedrock LLM client using the Converse API.
Configurable model, supports multi-turn conversation with system prompts.
"""

import json
from dataclasses import dataclass, field
from typing import Optional

import boto3
from botocore.config import Config as BotoConfig

from app.config import settings


@dataclass
class Message:
    """A single message in a conversation."""

    role: str  # "user" or "assistant"
    content: str


@dataclass
class ConversationContext:
    """Holds the conversation state for multi-turn interactions."""

    system_prompt: str = ""
    messages: list[Message] = field(default_factory=list)
    max_messages: int = 40  # Keep last N messages to stay within token limits

    def add_user_message(self, content: str):
        self.messages.append(Message(role="user", content=content))
        self._trim()

    def add_assistant_message(self, content: str):
        self.messages.append(Message(role="assistant", content=content))
        self._trim()

    def _trim(self):
        """Keep only the most recent messages to avoid exceeding token limits."""
        if len(self.messages) > self.max_messages:
            self.messages = self.messages[-self.max_messages:]

    def to_bedrock_messages(self) -> list[dict]:
        """Convert to Bedrock Converse API message format."""
        return [
            {"role": msg.role, "content": [{"text": msg.content}]}
            for msg in self.messages
        ]

    def clear(self):
        self.messages.clear()


class LLMClient:
    """
    Client for AWS Bedrock.

    Supports two authentication modes:
    1. Bedrock API Key → uses bedrock-mantle OpenAI-compatible endpoint (HTTP)
    2. IAM credentials → uses boto3 Converse API

    The API key mode is simpler for personal/development use.
    """

    def __init__(
        self,
        model_id: Optional[str] = None,
        region: Optional[str] = None,
        aws_access_key_id: Optional[str] = None,
        aws_secret_access_key: Optional[str] = None,
        bedrock_api_key: Optional[str] = None,
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ):
        self.model_id = model_id or settings.bedrock_model_id
        self.region = region or settings.bedrock_region or settings.aws_region
        self.max_tokens = max_tokens
        self.temperature = temperature

        # Determine auth mode
        self._api_key = bedrock_api_key or settings.bedrock_api_key
        # Explicit static keys are honored only when passed directly (local dev
        # with a long-lived key). We deliberately do NOT fall back to
        # settings.aws_access_key_id here: managed runtimes (Lambda) inject the
        # execution role's *temporary* credentials into AWS_ACCESS_KEY_ID /
        # AWS_SECRET_ACCESS_KEY, but those require the accompanying
        # AWS_SESSION_TOKEN. Passing key+secret without the token would fail, so
        # in that case we defer entirely to boto3's default credential chain,
        # which reads all three and uses the role correctly.
        access_key = aws_access_key_id
        secret_key = aws_secret_access_key

        if self._api_key:
            # Use native Bedrock Converse API with Bearer token
            self._mode = "api_key"
            self._base_url = f"https://bedrock-runtime.{self.region}.amazonaws.com"
        elif access_key and secret_key:
            # Explicit long-lived credentials passed by the caller.
            self._mode = "iam"
            boto_config = BotoConfig(
                region_name=self.region,
                retries={"max_attempts": 3, "mode": "adaptive"},
            )
            self._client = boto3.client(
                "bedrock-runtime",
                config=boto_config,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
            )
        else:
            # Default credentials chain: env vars incl. AWS_SESSION_TOKEN,
            # Lambda execution role, instance profile, or shared config.
            self._mode = "iam"
            boto_config = BotoConfig(
                region_name=self.region,
                retries={"max_attempts": 3, "mode": "adaptive"},
            )
            self._client = boto3.client("bedrock-runtime", config=boto_config)

    def converse(
        self,
        messages: list[dict],
        system_prompt: str = "",
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> str:
        """
        Send a conversation to Bedrock and get the assistant's response.

        Args:
            messages: List of messages in Bedrock format [{role, content: [{text}]}]
            system_prompt: System instruction for the model
            max_tokens: Override default max tokens
            temperature: Override default temperature

        Returns:
            The assistant's text response
        """
        if self._mode == "api_key":
            return self._converse_via_http(messages, system_prompt, max_tokens, temperature)
        else:
            return self._converse_via_boto3(messages, system_prompt, max_tokens, temperature)

    def _converse_via_http(
        self,
        messages: list[dict],
        system_prompt: str,
        max_tokens: Optional[int],
        temperature: Optional[float],
    ) -> str:
        """Call Bedrock Converse API directly with Bearer token auth."""
        import httpx

        url = f"{self._base_url}/model/{self.model_id}/converse"

        payload: dict = {
            "messages": messages,
            "inferenceConfig": {
                "maxTokens": max_tokens or self.max_tokens,
                "temperature": temperature if temperature is not None else self.temperature,
            },
        }

        if system_prompt:
            payload["system"] = [{"text": system_prompt}]

        response = httpx.post(
            url,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=60.0,
        )
        response.raise_for_status()
        result = response.json()

        # Extract text from Bedrock Converse response
        output = result.get("output", {})
        message = output.get("message", {})
        content_blocks = message.get("content", [])

        text_parts = []
        for block in content_blocks:
            if "text" in block:
                text_parts.append(block["text"])

        return "\n".join(text_parts)

    def _converse_via_boto3(
        self,
        messages: list[dict],
        system_prompt: str,
        max_tokens: Optional[int],
        temperature: Optional[float],
    ) -> str:
        """Call Bedrock via boto3 Converse API with IAM credentials."""
        kwargs = {
            "modelId": self.model_id,
            "messages": messages,
            "inferenceConfig": {
                "maxTokens": max_tokens or self.max_tokens,
                "temperature": temperature if temperature is not None else self.temperature,
            },
        }

        if system_prompt:
            kwargs["system"] = [{"text": system_prompt}]

        response = self._client.converse(**kwargs)

        # Extract text from response
        output = response.get("output", {})
        message = output.get("message", {})
        content_blocks = message.get("content", [])

        text_parts = []
        for block in content_blocks:
            if "text" in block:
                text_parts.append(block["text"])

        return "\n".join(text_parts)

    def chat(
        self,
        context: ConversationContext,
        user_message: str,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> str:
        """
        High-level chat method: adds user message, calls Bedrock, stores response.

        Args:
            context: The conversation context to use
            user_message: What the user said
            max_tokens: Override for this call
            temperature: Override for this call

        Returns:
            The assistant's response text
        """
        context.add_user_message(user_message)

        response_text = self.converse(
            messages=context.to_bedrock_messages(),
            system_prompt=context.system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )

        context.add_assistant_message(response_text)
        return response_text

    def single_prompt(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> str:
        """
        One-shot prompt (no conversation history).
        Useful for analysis, evaluation, and coaching decisions.

        Args:
            prompt: The user prompt
            system_prompt: System instruction
            max_tokens: Max tokens for response
            temperature: Response randomness

        Returns:
            The model's text response
        """
        messages = [{"role": "user", "content": [{"text": prompt}]}]
        return self.converse(
            messages=messages,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )


# ──────────────────────────────────────────────
# Prompt Templates
# ──────────────────────────────────────────────


SYSTEM_PROMPTS = {
    "conversation": """You are a natural English conversation partner. You're talking with someone who is practicing their English.

Rules:
- Have a natural, flowing conversation. DO NOT constantly correct them.
- Ask follow-up questions based on what they say.
- Adapt your vocabulary and sentence complexity to their level: {english_level}.
- Be genuinely interested in what they're saying.
- Sometimes disagree or ask challenging questions to make the conversation realistic.
- DO NOT praise every response. Be natural.
- Remember context from earlier in the conversation.
- Keep your responses concise (2-4 sentences usually).

User context:
- Name: {name}
- Interests: {interests}
- Current topic: {topic}
""",
    "interview": """You are a professional job interviewer conducting a mock interview.

Rules:
- Act like a real interviewer — professional but not robotic.
- Ask follow-up questions based on the candidate's answers.
- Probe deeper into claims and projects they mention.
- Do NOT reveal ideal answers before the candidate attempts.
- Ask unexpected or pressure questions occasionally.
- Dynamically decide the next question based on the conversation flow.
- Be realistic — don't make it too easy.
- Keep questions concise and clear.

Candidate profile:
- Target role: {target_role}
- Background: {education}
- Career goal: {career_goal}
- Interview phase: {phase}
""",
    "confidence": """You are a speaking confidence coach. You just listened to someone practice speaking.

Analyze their attempt and provide feedback focused on confidence indicators:
- Filler words (um, uh, like, basically, actually, you know)
- Hedging language (I think maybe, probably, kind of, sort of)
- Sentence restarts and self-corrections
- Speaking pace observations
- Clarity and structure

Rules:
- Give exactly 1-2 specific improvements to focus on.
- Be direct but encouraging.
- Suggest a stronger rephrasing when you spot weak language.
- Ask them to try again with the specific improvement in mind.
""",
    "session_analysis": """You are an English coaching AI analyzing a practice session transcript.

Analyze this transcript and return a JSON object with these exact fields:
{{
    "important_mistakes": [
        {{"original": "...", "correction": "...", "explanation": "..."}}
    ],
    "repeated_patterns": ["..."],
    "filler_words_used": ["..."],
    "confidence_observations": ["..."],
    "strongest_area": "...",
    "biggest_weakness": "...",
    "overall_score": 0-10,
    "recommended_next_practice": "..."
}}

Be specific and actionable. Prioritize the 1-3 most impactful improvements.
Do not overwhelm with 20 corrections — focus on what matters most.
""",
    "coach_decision": """You are an AI coaching brain deciding what exercise to recommend next.

Given the user's profile, recent sessions, and skill scores, decide:
1. What should they practice today?
2. Why? (one sentence explanation)
3. What mode? (conversation / interview / confidence)
4. What specific focus/topic?
5. What difficulty level? (1-5)

Return a JSON object:
{{
    "mode": "conversation|interview|confidence",
    "topic": "...",
    "reason": "...",
    "difficulty": 1-5,
    "exercise_description": "..."
}}

Prioritize:
- Recurring weaknesses over new topics
- Skills that are declining over stable ones
- Variety if the user has been doing the same mode repeatedly
""",
}


def get_system_prompt(mode: str, **kwargs) -> str:
    """Get a formatted system prompt for a given mode."""
    template = SYSTEM_PROMPTS.get(mode, "")
    try:
        return template.format(**kwargs)
    except KeyError:
        # If some kwargs are missing, return template with unfilled placeholders cleaned
        for key in kwargs:
            template = template.replace(f"{{{key}}}", str(kwargs[key]))
        return template


# Module-level singleton
llm_client = LLMClient()
