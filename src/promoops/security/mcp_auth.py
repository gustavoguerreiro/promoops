"""Adapter from :class:`JwtValidator` to the MCP SDK's ``TokenVerifier`` protocol."""

import logging

from mcp.server.auth.provider import AccessToken

from promoops.security.jwt import JwtValidator, TokenValidationError

logger = logging.getLogger(__name__)


def _matching_audience(expected: str, token_audiences: tuple[str, ...]) -> str | None:
    if expected in token_audiences:
        return expected
    return token_audiences[0] if token_audiences else None


class McpJwtTokenVerifier:
    def __init__(self, validator: JwtValidator) -> None:
        self._validator = validator

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            principal = await self._validator.validate(token)
        except TokenValidationError as exc:
            # Reason codes are safe to log; the token itself never is.
            logger.info("mcp_token_rejected", extra={"reason": exc.reason})
            return None
        return AccessToken(
            token=token,
            client_id=principal.client_id,
            scopes=sorted(principal.scopes),
            expires_at=principal.expires_at,
            # Taken from the token's own `aud` claim, not from our configuration, so that the SDK's
            # AuthSettings.validate_token_resource check is a genuinely independent second audience check.
            # (An earlier version reported the configured audience here, which made the SDK check vacuous.)
            resource=_matching_audience(principal.audience, principal.token_audiences),
            subject=principal.subject,
            claims={"iss": principal.issuer},
        )
