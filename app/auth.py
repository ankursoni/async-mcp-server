import secrets

from fastmcp.server.auth import AccessToken, TokenVerifier


class AccessKeyAuth(TokenVerifier):
    """Token verifier that validates a static access key sent as a bearer token."""

    def __init__(self, access_key: str):
        super().__init__()
        self._access_key = access_key

    async def verify_token(self, token: str) -> AccessToken | None:
        if not self._access_key:
            return None
        if not secrets.compare_digest(token, self._access_key):
            return None
        return AccessToken(
            token=token,
            client_id="api-key-client",
            scopes=[],
        )
