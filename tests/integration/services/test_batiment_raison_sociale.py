"""Raison sociale dérivée du SIREN : cohérence dans la session (IS-1963)."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.batiment import BatimentUpdate
from app.services import batiment as batiment_service

from tests.factory.batiment import BatimentFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.site import SiteFactory


class TestRaisonSocialeInSession:
    """La raison sociale suit le SIREN, y compris sans quitter la session."""

    async def test_siren_change_is_visible_without_leaving_the_session(
        self, integration_db_session: AsyncSession
    ):
        """
        GIVEN a batiment loaded in the session whose occupant SIREN resolves to an OP
        WHEN the SIREN is changed and the object flushed
        THEN re-reading in the SAME session returns the new raison sociale

        Garde-fou : une résolution par relation ORM chargée dans l'identity map
        renverrait ici l'ancien organisme (la re-requête ne réécrit pas un
        attribut déjà chargé).
        """
        site = await SiteFactory.create(session=integration_db_session)
        await OrganismePublicFactory.create(
            session=integration_db_session, id="111111111", nom="Ancienne Commune"
        )
        await OrganismePublicFactory.create(
            session=integration_db_session, id="222222222", nom="Nouvelle Commune"
        )
        created = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            siren_occupant="111111111",
        )

        batiment = await batiment_service.get_batiment_by_id(
            integration_db_session, created.id
        )
        assert batiment.raison_sociale_occupant == "Ancienne Commune"

        await batiment_service.apply_batiment_update(
            integration_db_session,
            batiment,
            BatimentUpdate(siren_occupant="222222222"),
        )
        await integration_db_session.flush()

        reloaded = await batiment_service.get_batiment_by_id(
            integration_db_session, created.id
        )
        assert reloaded is batiment
        assert reloaded.raison_sociale_occupant == "Nouvelle Commune"
