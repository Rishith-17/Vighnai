"""Load runtime secrets from SSM Parameter Store before settings are read.

Secrets are deliberately kept out of infrastructure templates, deployment state,
and this repository. The deployed service is given only a parameter path; the
values themselves are written once by an operator using the AWS CLI.

Only names the application already understands are accepted, so a compromised or
mistyped parameter cannot inject arbitrary configuration into the process.
"""

from __future__ import annotations

import logging
import os

LOGGER = logging.getLogger("app.secrets")

# Every parameter this loader is permitted to place into the environment.
ALLOWED_SECRET_NAMES = frozenset({
    "SARVAM_API_KEY",
    "DEEPGRAM_API_KEY",
    "BEDROCK_API_KEY",
    # Static AWS keys are intentionally absent. Managed runtimes inject their
    # own role credentials, and the execution role is granted model access
    # directly, so no long-lived AWS key needs to exist.
    "AZURE_SPEECH_KEY",
    "AZURE_SPEECH_REGION",
    "AZURE_SPEECH_ENDPOINT",
    "SUPABASE_JWT_ISSUER",
    "SUPABASE_JWKS_URL",
    "SUPABASE_JWT_AUDIENCE",
})


def load_secrets_from_ssm(prefix: str | None = None, *, region: str | None = None) -> list[str]:
    """Copy allow-listed SecureString parameters under ``prefix`` into the environment.

    Returns the names that were loaded. Never logs or returns any secret value.
    Existing environment variables win, so a local override is always possible.
    """
    path = (prefix if prefix is not None else os.environ.get("SSM_PARAMETER_PREFIX", "")).strip()
    if not path:
        return []
    if not path.startswith("/"):
        raise ValueError("SSM_PARAMETER_PREFIX must be an absolute parameter path.")

    import boto3

    client = boto3.client(
        "ssm", region_name=region or os.environ.get("AWS_REGION") or None
    )
    loaded: list[str] = []
    token: str | None = None
    while True:
        request = {"Path": path, "WithDecryption": True, "Recursive": False, "MaxResults": 10}
        if token:
            request["NextToken"] = token
        response = client.get_parameters_by_path(**request)
        for parameter in response.get("Parameters", ()):
            name = str(parameter.get("Name") or "").rsplit("/", 1)[-1].upper()
            if name not in ALLOWED_SECRET_NAMES:
                # Ignore rather than fail: an unrelated parameter under the same
                # path must never become application configuration.
                LOGGER.warning("secret_ignored", extra={"parameter": name})
                continue
            if os.environ.get(name):
                continue
            value = parameter.get("Value")
            if not isinstance(value, str) or not value:
                continue
            os.environ[name] = value
            loaded.append(name)
        token = response.get("NextToken")
        if not token:
            break
    LOGGER.info("secrets_loaded", extra={"count": len(loaded)})
    return loaded
