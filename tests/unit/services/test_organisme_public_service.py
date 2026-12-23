from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.type_op import TypeOpEnum
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.exceptions.referentiel import (
    SirenExternalLookupUnavailableError,
    SirenNotFoundError,
)
from app.models.organisme_public import OrganismePublic
from app.schemas.organisme_public import (
    OrganismePublicExternalVerificationSchema,
    OrganismePublicWithChildrenResponse,
)
from app.services.organisme_public import (
    lookup_siren_external,
    normalize_siren_input,
    resolve_siren_entity_type,
    retrieve_op_by_siren_with_children,
    validate_siren_exists_or_raise,
    verify_sirens_batch,
)


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


@pytest.fixture
def sample_op_id():
    return "123456789"


@pytest.fixture
def sample_organisme():
    return OrganismePublic(
        id="123456789",
        nom="Test Commune",
        type_op=TypeOpEnum.commune,
    )


@pytest.fixture
def sample_organisme_with_children():
    """Sample OP with children relationship."""
    parent_op = OrganismePublic(
        id="123456789",
        nom="Parent OP",
        type_op=TypeOpEnum.commune,
    )
    child_op = OrganismePublic(
        id="987654321",
        nom="Child OP",
        type_op=TypeOpEnum.commune,
    )
    parent_op.children = [child_op]
    return parent_op


class TestRetrieveOpByIdWithChildren:
    @pytest.mark.asyncio
    async def test_retrieve_op_success(self, mock_db, sample_organisme):
        """Test fetching OP successfully (children always loaded)."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_organisme
        mock_db.execute.return_value = mock_result

        result = await retrieve_op_by_siren_with_children(
            mock_db,
            sample_organisme.id,
        )

        assert result == OrganismePublicWithChildrenResponse.model_validate(
            sample_organisme, from_attributes=True
        )
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_retrieve_op_with_children_always_loaded(
        self, mock_db, sample_organisme_with_children
    ):
        """Test fetching OP with children always eagerly loaded."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_organisme_with_children
        mock_db.execute.return_value = mock_result

        result = await retrieve_op_by_siren_with_children(
            mock_db,
            sample_organisme_with_children.id,
        )

        assert result == OrganismePublicWithChildrenResponse.model_validate(
            sample_organisme_with_children, from_attributes=True
        )
        assert hasattr(result, "children")
        assert len(result.children) == 1
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_retrieve_op_not_found_raises_error(self, mock_db, sample_op_id):
        """Test 404 error when OP doesn't exist."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db.execute.return_value = mock_result

        with pytest.raises(OrganismePublicNotFoundError):
            await retrieve_op_by_siren_with_children(mock_db, sample_op_id)


def _build_mock_client(response_json: dict) -> MagicMock:
    """Build an httpx.AsyncClient mock that returns *response_json*."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = response_json
    mock_response.raise_for_status.return_value = None

    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    return mock_client


def _make_result(**overrides) -> dict:
    """Minimal valid result from the Recherche Entreprises API."""
    return {
        "siren": "123456789",
        "nom_complet": "MINISTERE DE LA TRANSITION ECOLOGIQUE",
        "nature_juridique": "7113",
        "complements": {"est_administration": True},
        "etat_administratif": "A",
    } | overrides


class TestLookupSirenExternal:
    @pytest.mark.asyncio
    async def test_lookup_siren_429_rate_limit(self, caplog):
        """Test that 429 rate limit errors are logged and re-raised."""
        # Create a mock response with 429 status
        mock_response = MagicMock()
        mock_response.status_code = 429
        mock_response.headers = {
            "Retry-After": "60",
            "Content-Type": "application/json",
        }

        # Create the HTTPStatusError that httpx raises
        mock_error = httpx.HTTPStatusError(
            "Rate limit exceeded",
            request=MagicMock(),
            response=mock_response,
        )

        # Mock the AsyncClient context manager
        mock_client = MagicMock()
        mock_client.get = AsyncMock(side_effect=mock_error)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "app.services.organisme_public.httpx.AsyncClient", return_value=mock_client
        ):
            with pytest.raises(httpx.HTTPStatusError):
                await lookup_siren_external("123456789")

        # Verify the warning was logged with headers
        assert any(
            "Rate limit (429)" in record.message and "123456789" in record.message
            for record in caplog.records
        )

    # ── happy-path tests ────────────────────────────────────────────

    @pytest.mark.asyncio
    async def test_est_administration_true(self):
        """est_administration = True → type = 'public'."""
        result = _make_result(complements={"est_administration": True})
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "public"
        assert schema.est_administration is True

    @pytest.mark.asyncio
    async def test_est_administration_false(self):
        """est_administration = False → type = 'private'."""
        result = _make_result(complements={"est_administration": False})
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "private"
        assert schema.est_administration is False

    @pytest.mark.asyncio
    async def test_deprecated_est_service_public_still_supported(self):
        """Deprecated est_service_public = True still works as a fallback."""
        result = _make_result(complements={"est_service_public": True})
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "public"
        assert schema.est_administration is True

    @pytest.mark.asyncio
    async def test_est_administration_takes_precedence_over_deprecated_field(self):
        """est_administration wins when both fields are present."""
        result = _make_result(
            complements={"est_administration": False, "est_service_public": True}
        )
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "private"
        assert schema.est_administration is False

    # ── nom_complet null handling ───────────────────────────────────

    @pytest.mark.asyncio
    async def test_nom_complet_is_null(self):
        """nom_complet = null → falls back to empty string."""
        result = _make_result()
        result["nom_complet"] = None  # JSON null
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.nom_complet == ""

    @pytest.mark.asyncio
    async def test_nom_complet_is_missing(self):
        """nom_complet key is missing entirely → falls back to empty string."""
        result = _make_result()
        del result["nom_complet"]
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.nom_complet == ""

    # ── est_administration null / missing handling ─────────────────

    @pytest.mark.asyncio
    async def test_est_administration_is_null(self):
        """est_administration = null → falls back to 'private', stored as False."""
        result = _make_result(complements={"est_administration": None})
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "private"
        assert schema.est_administration is False

    @pytest.mark.asyncio
    async def test_est_administration_key_missing(self):
        """complements dict exists but without est_administration key → 'private'."""
        result = _make_result(complements={"autre_chose": 1})
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "private"
        assert schema.est_administration is False

    # ── complements is null / missing ───────────────────────────────

    @pytest.mark.asyncio
    async def test_complements_is_null(self):
        """complements = null → should not crash, type = 'private'."""
        result = _make_result()
        result["complements"] = None  # JSON null
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "private"
        assert schema.est_administration is False

    @pytest.mark.asyncio
    async def test_complements_key_missing(self):
        """complements key absent → type = 'private'."""
        result = _make_result()
        del result["complements"]
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "private"
        assert schema.est_administration is False

    # ── nature_juridique null → bogus entry ─────────────────────────

    @pytest.mark.asyncio
    async def test_nature_juridique_null_returns_none(self):
        """nature_juridique = null means the SIREN does not really exist."""
        result = _make_result()
        result["nature_juridique"] = None
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is None

    # ── shell object (multiple nulls) ────────────────────────────────

    @pytest.mark.asyncio
    async def test_shell_object_all_nulls(self):
        """API returns a 'shell' object with most fields set to null → None."""
        result = {
            "siren": "123456789",
            "nom_complet": None,
            "nature_juridique": None,
            "complements": None,
            "etat_administratif": None,
        }
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is None

    @pytest.mark.asyncio
    async def test_shell_object_with_nature_juridique_but_null_est_administration(self):
        """Shell with a valid nature_juridique but est_administration = null."""
        result = {
            "siren": "123456789",
            "nom_complet": None,
            "nature_juridique": "7113",
            "complements": {"est_administration": None},
            "etat_administratif": None,
        }
        mock_client = _build_mock_client({"results": [result]})

        with patch(
            "app.services.organisme_public.httpx.AsyncClient",
            return_value=mock_client,
        ):
            schema = await lookup_siren_external("123456789")

        assert schema is not None
        assert schema.type == "private"
        assert schema.est_administration is False
        assert schema.nom_complet == ""


class TestValidateSirenExistsOrRaise:
    """Tests for the validate_siren_exists_or_raise helper."""

    @pytest.mark.asyncio
    async def test_returns_when_siren_in_db(self, mock_db, sample_organisme):
        """
        GIVEN a SIREN found in the local DB
        WHEN validate_siren_exists_or_raise is called
        THEN it returns silently without hitting the external API.
        """
        # GIVEN
        mock_db.scalar = AsyncMock(return_value=sample_organisme)

        with patch(
            "app.services.organisme_public.lookup_siren_external"
        ) as mock_external:
            # WHEN
            result = await validate_siren_exists_or_raise(mock_db, "123456789")

            # THEN
            assert result is None
            mock_external.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_when_external_api_finds_siren(self, mock_db):
        """
        GIVEN a SIREN missing in DB but found by the external API
        WHEN validate_siren_exists_or_raise is called
        THEN it returns silently.
        """
        # GIVEN
        mock_db.scalar = AsyncMock(return_value=None)
        external = OrganismePublicExternalVerificationSchema(
            siren="123456789",
            nom_complet="Test",
            type="public",
            nature_juridique=None,
            est_administration=True,
            etat_administratif=None,
        )

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(return_value=external),
        ):
            # WHEN
            result = await validate_siren_exists_or_raise(mock_db, "123456789")

            # THEN
            assert result is None

    @pytest.mark.asyncio
    async def test_raises_not_found_when_external_returns_none(self, mock_db):
        """
        GIVEN a SIREN missing in DB and not found by the external API
        WHEN validate_siren_exists_or_raise is called
        THEN SirenNotFoundError is raised.
        """
        # GIVEN
        mock_db.scalar = AsyncMock(return_value=None)

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(return_value=None),
        ):
            # WHEN / THEN
            with pytest.raises(SirenNotFoundError):
                await validate_siren_exists_or_raise(mock_db, "999999999")

    @pytest.mark.asyncio
    async def test_raises_unavailable_when_external_fails(self, mock_db):
        """
        GIVEN a SIREN missing in DB and the external API raises httpx.HTTPError
        WHEN validate_siren_exists_or_raise is called
        THEN SirenExternalLookupUnavailableError is raised.
        """
        # GIVEN
        mock_db.scalar = AsyncMock(return_value=None)

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(side_effect=httpx.ConnectError("boom")),
        ):
            # WHEN / THEN
            with pytest.raises(SirenExternalLookupUnavailableError):
                await validate_siren_exists_or_raise(mock_db, "123456789")


class TestResolveSirenEntityType:
    """SIREN resolution cascade shared by /verify and the login snapshot."""

    @pytest.mark.asyncio
    @patch("app.services.organisme_public.get_op_by_siren", new_callable=AsyncMock)
    async def test_known_op_resolves_from_database(
        self, mock_get_op, mock_db, sample_organisme
    ):
        """GIVEN a SIREN present in organisme_public
        WHEN resolving the entity type
        THEN the referentiel answers alone, without any external call
        """
        mock_get_op.return_value = sample_organisme

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            new_callable=AsyncMock,
        ) as mock_lookup:
            result = await resolve_siren_entity_type(mock_db, "123456789")

        assert result.status == "known_op"
        assert result.op_name == "Test Commune"
        assert result.type == "public"
        assert result.source == "database"
        mock_lookup.assert_not_awaited()

    @pytest.mark.asyncio
    @patch(
        "app.services.organisme_public.lookup_siren_external", new_callable=AsyncMock
    )
    @patch("app.services.organisme_public.get_op_by_siren", new_callable=AsyncMock)
    async def test_public_administration_resolves_from_external_api(
        self, mock_get_op, mock_lookup, mock_db
    ):
        """GIVEN a SIREN absent from the referentiel but known as an
        administration by the external API
        WHEN resolving the entity type
        THEN it is flagged public_op_external with the API name
        """
        mock_get_op.return_value = None
        mock_lookup.return_value = OrganismePublicExternalVerificationSchema(
            siren="110090016",
            nom_complet="MINISTERE DES ARMEES",
            type="public",
            nature_juridique="7120",
            est_administration=True,
            etat_administratif="A",
        )

        result = await resolve_siren_entity_type(mock_db, "110090016")

        assert result.status == "public_op_external"
        assert result.op_name == "MINISTERE DES ARMEES"
        assert result.source == "external_api"

    @pytest.mark.asyncio
    @patch(
        "app.services.organisme_public.lookup_siren_external", new_callable=AsyncMock
    )
    @patch("app.services.organisme_public.get_op_by_siren", new_callable=AsyncMock)
    async def test_private_entity_resolves_from_external_api(
        self, mock_get_op, mock_lookup, mock_db
    ):
        """GIVEN a SIREN identified as a private entity by the external API
        WHEN resolving the entity type
        THEN it is flagged private_entity with the API name
        """
        mock_get_op.return_value = None
        mock_lookup.return_value = OrganismePublicExternalVerificationSchema(
            siren="978657120",
            nom_complet="SASU FNCCR",
            type="private",
            nature_juridique="5710",
            est_administration=False,
            etat_administratif="A",
        )

        result = await resolve_siren_entity_type(mock_db, "978657120")

        assert result.status == "private_entity"
        assert result.op_name == "SASU FNCCR"
        assert result.type == "private"

    @pytest.mark.asyncio
    @patch(
        "app.services.organisme_public.lookup_siren_external", new_callable=AsyncMock
    )
    @patch("app.services.organisme_public.get_op_by_siren", new_callable=AsyncMock)
    async def test_unknown_siren_resolves_to_not_found(
        self, mock_get_op, mock_lookup, mock_db
    ):
        """GIVEN a SIREN unknown to both the referentiel and the external API
        WHEN resolving the entity type
        THEN it is flagged not_found with an empty name and no type
        """
        mock_get_op.return_value = None
        mock_lookup.return_value = None

        result = await resolve_siren_entity_type(mock_db, "999999999")

        assert result.status == "not_found"
        assert result.op_name == ""
        assert result.type is None

    @pytest.mark.asyncio
    @patch(
        "app.services.organisme_public.lookup_siren_external", new_callable=AsyncMock
    )
    @patch("app.services.organisme_public.get_op_by_siren", new_callable=AsyncMock)
    async def test_external_api_failure_propagates(
        self, mock_get_op, mock_lookup, mock_db
    ):
        """GIVEN the external API failing
        WHEN resolving the entity type
        THEN the error propagates: callers choose how to degrade
        (503 for the verify endpoint, swallowed for the login snapshot)
        """
        mock_get_op.return_value = None
        mock_lookup.side_effect = httpx.ConnectTimeout("timeout")

        with pytest.raises(httpx.ConnectTimeout):
            await resolve_siren_entity_type(mock_db, "978657120")


def _op_row(siren: str, nom: str, type_op: TypeOpEnum = TypeOpEnum.commune):
    """Row as returned by the (id, nom, type_op) query of verify_sirens_batch."""
    return SimpleNamespace(id=siren, nom=nom, type_op=type_op)


class TestNormalizeSirenInput:
    @pytest.mark.parametrize(
        "raw",
        [
            "200054781",
            "200 054 781",
            "200-054-781",
            "200.054.781",
            "  200054781  ",
            "\t200 054-781\n",
            "200\u00a0054\u00a0781",
        ],
    )
    def test_separators_and_padding_are_removed(self, raw):
        """GIVEN a SIREN typed with spaces, dashes, dots or padding
        WHEN normalizing it
        THEN only the 9 digits remain
        """
        assert normalize_siren_input(raw) == "200054781"


class TestVerifySirensBatch:
    @pytest.mark.asyncio
    async def test_all_known_sirens_are_found(self, mock_db):
        """GIVEN SIRENs that all exist in the database
        WHEN verifying the list
        THEN every result is found with the OP siren, nom and type
        """
        # The database answers in another order than the input.
        mock_db.execute.return_value = [
            _op_row("784383304", "FNCCR", TypeOpEnum.syndicat_mixte),
            _op_row("200054781", "Métropole du Grand Paris", TypeOpEnum.metro),
        ]

        response = await verify_sirens_batch(mock_db, ["200054781", "784383304"])

        assert [r.status for r in response.results] == ["found", "found"]
        first, second = response.results
        assert first.input == "200054781"
        assert first.siren == "200054781"
        assert first.error is None
        assert first.op.siren == "200054781"
        assert first.op.nom == "Métropole du Grand Paris"
        assert first.op.type_op == TypeOpEnum.metro
        assert second.op.siren == "784383304"
        assert second.op.nom == "FNCCR"
        assert second.op.type_op == TypeOpEnum.syndicat_mixte
        assert response.summary.model_dump() == {"total": 2, "found": 2, "errors": 0}

    @pytest.mark.asyncio
    async def test_mixed_list_keeps_input_order(self, mock_db):
        """GIVEN a list mixing a known OP, a duplicate, a bad format and an unknown
        WHEN verifying the list
        THEN results[i] describes sirens[i] with the expected status and code
        """
        mock_db.execute.return_value = [
            _op_row("200054781", "Métropole du Grand Paris", TypeOpEnum.metro)
        ]
        sirens = ["12345", "200054781", "999999999", "200 054 781"]

        response = await verify_sirens_batch(mock_db, sirens)

        assert [r.input for r in response.results] == sirens
        assert [r.siren for r in response.results] == [
            None,
            "200054781",
            "999999999",
            "200054781",
        ]
        assert [r.status for r in response.results] == [
            "error",
            "found",
            "error",
            "error",
        ]
        assert [r.error.code if r.error else None for r in response.results] == [
            "invalid_format",
            None,
            "not_found",
            "duplicate",
        ]
        assert [r.error.message if r.error else None for r in response.results] == [
            "Le SIREN doit contenir 9 chiffres",
            None,
            "OP inconnu dans IPPER",
            "SIREN déjà présent dans la liste",
        ]
        assert all(r.op is None for r in response.results if r.error)
        assert response.summary.model_dump() == {"total": 4, "found": 1, "errors": 3}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "raw", ["200 054 781", "200-054-781", "200.054.781", "  200054781 "]
    )
    async def test_formatted_siren_is_recognized(self, mock_db, raw):
        """GIVEN a known SIREN typed with separators
        WHEN verifying it
        THEN it is found, input is echoed as typed and siren is normalized
        """
        mock_db.execute.return_value = [
            _op_row("200054781", "Métropole du Grand Paris", TypeOpEnum.metro)
        ]

        response = await verify_sirens_batch(mock_db, [raw])

        result = response.results[0]
        assert result.input == raw
        assert result.siren == "200054781"
        assert result.status == "found"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "raw",
        ["", "   ", "12345", "1234567890", "12345678A", "U12345678", "١٢٣٤٥٦٧٨٩"],
    )
    async def test_invalid_format(self, mock_db, raw):
        """GIVEN a value that is not exactly 9 digits once normalized
        WHEN verifying it
        THEN it is in error invalid_format, without siren, and no query is run
        """
        response = await verify_sirens_batch(mock_db, [raw])

        result = response.results[0]
        assert result.input == raw
        assert result.siren is None
        assert result.status == "error"
        assert result.op is None
        assert result.error.code == "invalid_format"
        mock_db.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_only_first_occurrence_is_resolved(self, mock_db):
        """GIVEN a found SIREN and an unknown SIREN, each repeated
        WHEN verifying the list
        THEN the first occurrences are resolved and the next ones are duplicate
        """
        mock_db.execute.return_value = [_op_row("200054781", "MGP", TypeOpEnum.metro)]

        response = await verify_sirens_batch(
            mock_db,
            ["200054781", "999999999", "200-054-781", "999 999 999", "200054781"],
        )

        assert [r.error.code if r.error else r.status for r in response.results] == [
            "found",
            "not_found",
            "duplicate",
            "duplicate",
            "duplicate",
        ]
        assert response.summary.model_dump() == {"total": 5, "found": 1, "errors": 4}

    @pytest.mark.asyncio
    @patch(
        "app.services.organisme_public.lookup_siren_external", new_callable=AsyncMock
    )
    async def test_single_query_and_no_external_call(self, mock_lookup, mock_db):
        """GIVEN a large list of valid, invalid and repeated SIRENs
        WHEN verifying the list
        THEN exactly one query is run and the external API is never called
        """
        mock_db.execute.return_value = []
        sirens = [f"{i:09d}" for i in range(300)] + ["bad"] * 100 + ["000000001"] * 100

        response = await verify_sirens_batch(mock_db, sirens)

        assert mock_db.execute.await_count == 1
        mock_lookup.assert_not_called()
        assert response.summary.model_dump() == {
            "total": 500,
            "found": 0,
            "errors": 500,
        }
