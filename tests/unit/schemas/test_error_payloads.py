"""The OpenAPI schemas of the validation error payloads.

They document what the routes answer on a 422: ``detail[]`` always, plus the
business envelope ``{message, name, status_code}`` when a service rule raised
it. Their examples are the reference a client team reads, and their config must
keep rejecting the keys the handler never writes: a duplicated ``model_config``
assignment silently drops ``extra="forbid"``.
"""

from pydantic import ValidationError
import pytest

from app.schemas.error import FieldValidationErrorResponse, ValidationErrorItemSchema


ITEM = {
    "type": "value_error.siren_not_found",
    "loc": ["body", "sirenProprietaire"],
    "msg": "Le SIREN 000000001 est introuvable.",
    "input": "000000001",
}

SCHEMAS = [
    pytest.param(ValidationErrorItemSchema, id="item"),
    pytest.param(FieldValidationErrorResponse, id="response"),
]

FIRST_EXAMPLE_CODES = [
    pytest.param(ValidationErrorItemSchema, lambda example: example["type"], id="item"),
    pytest.param(
        FieldValidationErrorResponse,
        lambda example: example["detail"][0]["type"],
        id="response",
    ),
]


@pytest.mark.parametrize("schema", SCHEMAS)
def test_schema_forbids_unknown_keys(schema):
    """GIVEN one of the two validation error schemas
    WHEN its JSON schema is generated
    THEN unknown keys are refused, so the documented body is the one the
         handler writes
    """
    assert schema.model_config["extra"] == "forbid"
    assert schema.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize(("schema", "first_code"), FIRST_EXAMPLE_CODES)
def test_schema_keeps_its_published_examples(schema, first_code):
    """GIVEN one of the two validation error schemas
    WHEN the OpenAPI schema is generated
    THEN the published example still shows a located ``value_error.`` code
    """
    examples = schema.model_json_schema()["examples"]

    assert examples
    assert first_code(examples[0]) == "value_error.siren_not_found"


def test_item_rejects_an_unknown_key():
    """GIVEN a detail entry carrying a key the handler never writes
    WHEN it is validated
    THEN it is rejected
    """
    with pytest.raises(ValidationError):
        ValidationErrorItemSchema.model_validate(ITEM | {"unexpected": 1})


def test_item_documents_the_extra_keys_of_a_pydantic_error():
    """GIVEN a detail entry as FastAPI writes an error of a built-in validator
    WHEN it is validated
    THEN its extras (``url``, ``ctx``) are part of the documented shape: the
         published 422 body is the one clients actually receive
    """
    item = ValidationErrorItemSchema.model_validate(
        ITEM
        | {
            "type": "greater_than_equal",
            "url": "https://errors.pydantic.dev/2.12/v/greater_than_equal",
            "ctx": {"ge": 0.0},
        }
    )

    assert item.url == "https://errors.pydantic.dev/2.12/v/greater_than_equal"
    assert item.ctx == {"ge": 0.0}


def test_response_keeps_the_business_envelope_next_to_the_detail():
    """GIVEN a business error body
    WHEN it is validated
    THEN the envelope and the located detail are both kept, and a body carrying
         the detail alone (a Pydantic error) is valid too
    """
    response = FieldValidationErrorResponse.model_validate(
        {
            "message": ITEM["msg"],
            "name": "SirenNotFoundError",
            "status_code": 422,
            "detail": [ITEM],
        }
    )

    assert response.detail[0].loc == ["body", "sirenProprietaire"]
    assert (
        FieldValidationErrorResponse.model_validate({"detail": [ITEM]}).message is None
    )
