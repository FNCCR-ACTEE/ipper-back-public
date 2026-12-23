from pydantic import ValidationError
import pytest

from app.schemas.authentication import LoginRequest


class TestLoginRequest:
    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"code": "abc", "nonce": ""}, id="empty-nonce"),
            pytest.param({"code": "", "nonce": "n-123"}, id="empty-code"),
        ],
    )
    def test_empty_code_or_nonce_is_rejected(self, payload):
        """GIVEN a login request with an empty authorization code or nonce
        WHEN it is validated
        THEN it is rejected before reaching the identity provider
        """
        with pytest.raises(ValidationError):
            LoginRequest.model_validate(payload)

    def test_code_and_nonce_are_accepted(self):
        """GIVEN a login request with a code and a nonce
        WHEN it is validated
        THEN both are kept as sent
        """
        request = LoginRequest.model_validate({"code": "abc", "nonce": "n-123"})

        assert (request.code, request.nonce) == ("abc", "n-123")
