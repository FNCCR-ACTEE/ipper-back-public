"""Unit tests for API key derived views, management contract and scope validation."""

from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
import pytest

from app.exceptions.partner import (
    PartnerKeyCollectiviteScopeError,
    PartnerKeyInvalidScopeError,
    PartnerKeyScopeRequiresGlobalError,
)
from app.models.partner import Partner, PartnerScope
from app.schemas.partner import (
    PartnerKeyCreate,
    PartnerKeyPortee,
    PartnerKeyStatus,
    PartnerKeyUpdate,
    PartnerKeyUsage,
)
from app.services.partner import (
    compute_portee,
    compute_scopes,
    compute_status,
    compute_usage,
)


def _key(*, revoked_at=None, expires_at=None) -> Partner:
    return Partner(revoked_at=revoked_at, expires_at=expires_at)


class TestComputeStatus:
    def test_active_when_no_expiry_no_revocation(self):
        assert compute_status(_key()) is PartnerKeyStatus.active

    def test_active_when_expiry_in_future(self):
        future = datetime.now(UTC) + timedelta(days=1)
        assert compute_status(_key(expires_at=future)) is PartnerKeyStatus.active

    def test_expired_when_expiry_in_past(self):
        past = datetime.now(UTC) - timedelta(seconds=1)
        assert compute_status(_key(expires_at=past)) is PartnerKeyStatus.expired

    def test_revoked_takes_precedence_over_expiry(self):
        past = datetime.now(UTC) - timedelta(days=1)
        now = datetime.now(UTC)
        assert compute_status(_key(revoked_at=now, expires_at=past)) is (
            PartnerKeyStatus.revoked
        )


class TestPartnerKeyCreateReach:
    """Flat management contract: portée + opIds + scopes → internal scope map."""

    def _create(self, **overrides) -> PartnerKeyCreate:
        payload = {
            "name": "Lauréat",
            "portee": PartnerKeyPortee.tous_les_op,
            "scopes": ["sites_batiments:read"],
            "expires_at": None,
        }
        payload.update(overrides)
        return PartnerKeyCreate(**payload)

    def test_tous_les_op_maps_to_global_entry(self):
        """GIVEN a key reaching every OP
        WHEN the internal scope map is built
        THEN it holds a single "global" entry
        """
        assert self._create().to_scope_map() == {"global": ["sites_batiments:read"]}

    def test_op_choisis_maps_each_op_and_dedupes(self):
        """GIVEN chosen OPs listed twice and a duplicated scope
        WHEN the internal scope map is built
        THEN each OP appears once with the de-duplicated scopes
        """
        key = self._create(
            portee=PartnerKeyPortee.op_choisis,
            op_ids=["219400801", "200054781", "219400801"],
            scopes=["energies_pdl:read", "energies_pdl:read", "sites_batiments:read"],
        )

        assert key.to_scope_map() == {
            "219400801": ["energies_pdl:read", "sites_batiments:read"],
            "200054781": ["energies_pdl:read", "sites_batiments:read"],
        }

    def test_op_choisis_requires_at_least_one_op(self):
        with pytest.raises(ValidationError):
            self._create(portee=PartnerKeyPortee.op_choisis, op_ids=[])

    def test_tous_les_op_rejects_an_op_list(self):
        with pytest.raises(ValidationError):
            self._create(op_ids=["219400801"])

    @pytest.mark.parametrize("scope", ["stats:read", "administration:write"])
    def test_global_only_scopes_require_tous_les_op(self, scope):
        """GIVEN the usage statistics or the site import scope
        WHEN granted on chosen OPs
        THEN it is rejected: those scopes only exist on « Tous les OP »
        """
        with pytest.raises(PartnerKeyScopeRequiresGlobalError):
            self._create(
                portee=PartnerKeyPortee.op_choisis,
                op_ids=["219400801"],
                scopes=[scope],
            )

    def test_rejects_unknown_scope(self):
        with pytest.raises(PartnerKeyInvalidScopeError):
            self._create(scopes=["energies_pdl:launch"])

    def test_rejects_empty_scopes(self):
        with pytest.raises(ValidationError):
            self._create(scopes=[])

    def test_rejects_blank_name(self):
        with pytest.raises(ValidationError):
            self._create(name="   ")


class TestPartnerKeyCollectiviteCreate:
    def _payload(self, **overrides) -> dict:
        payload = {
            "name": "Outil",
            "owner_op_id": "219400801",
            "scopes": ["sites_batiments:read", "flotte_vehicules:read"],
            "expires_at": datetime.now(UTC) + timedelta(days=90),
        }
        payload.update(overrides)
        return payload

    def test_reach_is_the_owner_op(self):
        """GIVEN a collectivité payload
        WHEN the scope map is built
        THEN every scope lands on the owner OP, nothing global
        """
        create = PartnerKeyCreate(**self._payload())
        assert create.to_scope_map() == {
            "219400801": ["sites_batiments:read", "flotte_vehicules:read"]
        }

    @pytest.mark.parametrize(
        "overrides",
        [
            {"portee": PartnerKeyPortee.tous_les_op},
            {"portee": PartnerKeyPortee.op_choisis, "op_ids": ["219400801"]},
            {"op_ids": ["219400801"]},
            {"expires_at": None},
            {"expires_at": datetime.now(UTC) + timedelta(days=367)},
            {"expires_at": datetime.now(UTC) - timedelta(minutes=1)},
        ],
    )
    def test_explicit_reach_and_bad_expiry_are_rejected(self, overrides):
        with pytest.raises(ValidationError):
            PartnerKeyCreate(**self._payload(**overrides))

    @pytest.mark.parametrize("scope", ["stats:read", "administration:write"])
    def test_only_data_reads_are_allowed(self, scope):
        with pytest.raises(PartnerKeyCollectiviteScopeError):
            PartnerKeyCreate(**self._payload(scopes=[scope]))

    def test_naive_expiry_is_taken_as_utc(self):
        create = PartnerKeyCreate(
            **self._payload(expires_at=datetime.now() + timedelta(days=30))
        )
        assert create.expires_at.tzinfo is UTC

    def test_internal_key_still_requires_a_portee(self):
        with pytest.raises(ValidationError):
            PartnerKeyCreate(
                name="Lauréat", scopes=["sites_batiments:read"], expires_at=None
            )


class TestPartnerKeyUpdateReach:
    def test_label_only_update_has_no_scope_map(self):
        update = PartnerKeyUpdate(name="Renommée", commentaire="x")
        assert update.to_scope_map() is None

    def test_portee_and_scopes_travel_together(self):
        """GIVEN a reach change stating the portée but not the scopes
        WHEN the payload is validated
        THEN it is rejected: the mapping is declarative and must be complete
        """
        with pytest.raises(ValidationError):
            PartnerKeyUpdate(portee=PartnerKeyPortee.tous_les_op)
        with pytest.raises(ValidationError):
            PartnerKeyUpdate(scopes=["sites_batiments:read"])

    def test_op_ids_cannot_travel_alone(self):
        """GIVEN a payload with only an OP list
        WHEN the payload is validated
        THEN it is rejected instead of being silently ignored
        """
        with pytest.raises(ValidationError):
            PartnerKeyUpdate(op_ids=["219400801"])

    def test_name_may_be_omitted_but_not_nulled(self):
        """GIVEN a payload nulling the label (a NOT NULL column)
        WHEN the payload is validated
        THEN it is rejected, while omitting the label is fine
        """
        with pytest.raises(ValidationError):
            PartnerKeyUpdate.model_validate({"name": None})
        assert PartnerKeyUpdate.model_validate({"commentaire": "x"}).name is None

    def test_full_reach_builds_the_map(self):
        update = PartnerKeyUpdate(
            portee=PartnerKeyPortee.op_choisis,
            op_ids=["219400801"],
            scopes=["sites_batiments:read"],
        )
        assert update.to_scope_map() == {"219400801": ["sites_batiments:read"]}


class TestDerivedViews:
    def _key(self, *, owner_op_id=None, rows=()) -> Partner:
        partner = Partner(owner_op_id=owner_op_id)
        partner.op_scopes = [
            PartnerScope(op_id=op_id, scope=scope) for op_id, scope in rows
        ]
        return partner

    def test_usage_from_owner(self):
        assert compute_usage(self._key()) is PartnerKeyUsage.interne
        assert (
            compute_usage(self._key(owner_op_id="219400801"))
            is PartnerKeyUsage.collectivite
        )

    def test_portee_is_tous_les_op_when_a_global_row_exists(self):
        rows = [("219400801", "sites_batiments:read"), (None, "stats:read")]
        assert compute_portee(self._key(rows=rows)) is PartnerKeyPortee.tous_les_op
        assert compute_portee(self._key(rows=rows[:1])) is PartnerKeyPortee.op_choisis

    def test_scopes_are_distinct_in_row_order(self):
        rows = [
            ("219400801", "energies_pdl:read"),
            ("200054781", "sites_batiments:read"),
            ("200054781", "energies_pdl:read"),
        ]
        assert compute_scopes(self._key(rows=rows)) == [
            "energies_pdl:read",
            "sites_batiments:read",
        ]
