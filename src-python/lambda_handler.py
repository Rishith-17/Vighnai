"""AWS Lambda entry point for the owner-scoped backend.

Secrets are pulled from SSM before application settings are constructed, so no
provider key is ever stored in an infrastructure template or deployment state.
"""

from __future__ import annotations

from app.secret_loader import load_secrets_from_ssm

# Must run before `main` is imported: pydantic settings are read at import time.
load_secrets_from_ssm()

from mangum import Mangum  # noqa: E402

from main import app  # noqa: E402

# Function URLs deliver payload format 2.0. Responses are buffered, so the
# function timeout (not API Gateway's 29-second cap) bounds a request.
handler = Mangum(app, lifespan="on", api_gateway_base_path="/")
