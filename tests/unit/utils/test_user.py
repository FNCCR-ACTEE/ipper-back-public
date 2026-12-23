"""Unit tests for the account segmentation rules of the partner statistics."""

import pytest

from app.enums.origine_compte import OrigineCompteEnum
from app.enums.segment_op import SegmentOpEnum
from app.enums.type_op import TypeOpEnum
from app.utils.user import SEGMENT_PAR_TYPE_OP, origine_compte, segment_op


class TestSegmentOp:
    def test_every_type_op_has_a_segment(self):
        """
        GIVEN the TypeOpEnum values
        WHEN looking them up in the segment mapping
        THEN none is missing, so a new OP type cannot fall silently into autre
        """
        assert set(SEGMENT_PAR_TYPE_OP) == set(TypeOpEnum)

    @pytest.mark.parametrize(
        ("type_op", "attendu"),
        [
            ("sivom", SegmentOpEnum.syndicat),
            ("syndicat_intercommunal_a_vocation_multiple", SegmentOpEnum.syndicat),
            ("epci_sfp", SegmentOpEnum.syndicat),
            ("commune", SegmentOpEnum.collectivite),
            ("cc", SegmentOpEnum.collectivite),
            ("region", SegmentOpEnum.collectivite),
            ("agence_etat", SegmentOpEnum.autre),
            (None, SegmentOpEnum.autre),
        ],
    )
    def test_segment_from_type_op(self, type_op, attendu):
        """
        GIVEN the type of an account's main OP, or no OP
        WHEN computing its segment
        THEN syndicats, collectivités and the rest are told apart
        """
        assert segment_op(type_op) == attendu


def _origine(**overrides):
    params = {
        "creation_op_acceptee": False,
        "demande_acceptee": False,
        "siret": None,
        "op_ids_directs": [],
        "is_active": False,
    }
    params.update(overrides)
    return origine_compte(**params)


class TestOrigineCompte:
    def test_accepted_op_creation_wins_over_everything(self):
        """
        GIVEN an account with an accepted OP creation request, an accepted access
              request and a role on the OP of its SIRET
        WHEN computing its origin
        THEN the OP creation is the origin
        """
        assert (
            _origine(
                creation_op_acceptee=True,
                demande_acceptee=True,
                siret="21000000100017",
                op_ids_directs=["210000001"],
                is_active=True,
            )
            == OrigineCompteEnum.creation_op
        )

    def test_accepted_access_request_wins_over_the_roles(self):
        """
        GIVEN an account with an accepted access request and a role on the OP
              of its SIRET
        WHEN computing its origin
        THEN the access request is the origin
        """
        assert (
            _origine(
                demande_acceptee=True,
                siret="21000000100017",
                op_ids_directs=["210000001"],
            )
            == OrigineCompteEnum.demande_acces
        )

    def test_role_on_the_op_of_the_siret_is_a_siret_attachment(self):
        """
        GIVEN an account holding a direct role on the OP its ProConnect SIRET
              belongs to, among other roles
        WHEN computing its origin
        THEN it was attached through its SIRET
        """
        assert (
            _origine(
                siret=" 21000000100017 ", op_ids_directs=["250000001", "210000001"]
            )
            == OrigineCompteEnum.rattachement_siret
        )

    def test_other_direct_role_was_granted_by_an_op_admin(self):
        """
        GIVEN an account holding a direct role on an OP foreign to its SIRET
        WHEN computing its origin
        THEN an OP admin attached it
        """
        assert (
            _origine(siret="21000000100017", op_ids_directs=["250000001"])
            == OrigineCompteEnum.admin_op
        )

    def test_active_account_without_role_was_activated_by_an_ipper_admin(self):
        """
        GIVEN an active account without any direct OP role
        WHEN computing its origin
        THEN an IPPER admin activated it
        """
        assert _origine(is_active=True) == OrigineCompteEnum.admin_ipper

    def test_pending_account_has_no_origin(self):
        """
        GIVEN an inactive account without request nor role
        WHEN computing its origin
        THEN the origin is unknown
        """
        assert _origine() is None
