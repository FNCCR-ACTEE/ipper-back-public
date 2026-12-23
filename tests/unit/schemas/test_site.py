"""
Tests unitaires pour les schémas Site.

GIVEN: Schémas Pydantic Site avec champs obligatoires définis
WHEN: Validation avec différents payloads
THEN: Validation réussit ou échoue selon les règles définies
"""

from pydantic import ValidationError
import pytest

from app.schemas.site import SiteCreate, SiteResponse, SiteUpdate


class TestSiteCreateMandatoryFields:
    """Test des champs obligatoires pour SiteCreate"""

    def test_site_create_with_only_mandatory_fields(self):
        """
        GIVEN: Un payload SiteCreate avec UNIQUEMENT les champs obligatoires
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test Minimal",
            "usagePrincipal": "ecole",
            "parcelles": ["PARCELLE_001"],
        }

        # WHEN
        site = SiteCreate.model_validate(payload)

        # THEN
        assert site.op_id == "123456789"
        assert site.nom == "Site Test Minimal"
        assert site.usage_principal.value == "ecole"
        assert len(site.parcelles) == 1
        assert site.parcelles[0] == "PARCELLE_001"
        # Optionnels
        assert site.adresse_principale is None  # optional since IS-1826
        assert site.est_verifie is False  # default value
        assert site.batiments == []  # default empty list

    def test_site_create_missing_nom_fails(self):
        """
        GIVEN: Un payload SiteCreate sans le champ obligatoire 'nom'
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            # "nom": manquant
            "usagePrincipal": "ecole",
            "parcelles": ["PARCELLE_001"],
            "adressePrincipale": "92040_0000_9999",
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            SiteCreate.model_validate(payload)

        assert "nom" in str(exc_info.value)

    def test_site_create_missing_usage_principal_fails(self):
        """
        GIVEN: Un payload SiteCreate sans le champ obligatoire 'usagePrincipal'
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test",
            # "usagePrincipal": manquant
            "parcelles": ["PARCELLE_001"],
            "adressePrincipale": "92040_0000_9999",
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            SiteCreate.model_validate(payload)

        assert "usagePrincipal" in str(exc_info.value)

    def test_site_create_without_emprise_succeeds(self):
        """
        GIVEN: Un payload SiteCreate sans emprise
        WHEN: Validation du schéma
        THEN: Validation réussit : l'emprise n'est plus un champ d'entrée, elle est
              calculée côté backend à partir des parcelles (API référentiels)
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test",
            "usagePrincipal": "ecole",
            "parcelles": ["PARCELLE_001"],
            "adressePrincipale": "92040_0000_9999",
        }

        # WHEN
        site = SiteCreate.model_validate(payload)

        # THEN
        assert site.nom == "Site Test"
        assert "emprise" not in SiteCreate.model_fields

    def test_site_create_ignores_legacy_emprise_payload(self):
        """
        GIVEN: Un payload SiteCreate qui contient encore une emprise (client legacy)
        WHEN: Validation du schéma
        THEN: Validation réussit et l'emprise fournie est ignorée (non stockée
              dans le modèle, l'emprise est désormais dérivée des parcelles)
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test Legacy",
            "usagePrincipal": "ecole",
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            "parcelles": ["PARCELLE_001"],
            "adressePrincipale": "92040_0000_9999",
        }

        # WHEN
        site = SiteCreate.model_validate(payload)

        # THEN
        assert site.nom == "Site Test Legacy"
        assert "emprise" not in SiteCreate.model_fields
        assert not hasattr(site, "emprise")

    def test_site_create_empty_parcelles_fails(self):
        """
        GIVEN: Un payload SiteCreate avec parcelles vide (min_length=1)
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test",
            "usagePrincipal": "ecole",
            "parcelles": [],  # vide !
            "adressePrincipale": "92040_0000_9999",
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            SiteCreate.model_validate(payload)

        assert "parcelles" in str(exc_info.value)

    def test_site_create_without_adresse_principale_succeeds(self):
        """
        GIVEN: Un payload SiteCreate sans adressePrincipale (optionnel, IS-1826)
        WHEN: Validation du schéma
        THEN: Validation réussit et adresse_principale vaut None
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test",
            "usagePrincipal": "ecole",
            "parcelles": ["PARCELLE_001"],
            # "adressePrincipale": absent (optionnel)
        }

        # WHEN
        site = SiteCreate.model_validate(payload)

        # THEN
        assert site.nom == "Site Test"
        assert site.adresse_principale is None

    def test_site_create_with_explicit_null_adresse_principale_succeeds(self):
        """
        GIVEN: Un payload SiteCreate avec adressePrincipale explicitement null
        WHEN: Validation du schéma
        THEN: Validation réussit et adresse_principale vaut None
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test",
            "usagePrincipal": "ecole",
            "parcelles": ["PARCELLE_001"],
            "adressePrincipale": None,
        }

        # WHEN
        site = SiteCreate.model_validate(payload)

        # THEN
        assert site.adresse_principale is None

    def test_site_create_accepts_new_usage_key(self):
        """
        GIVEN: Un payload SiteCreate avec un nouvel usage (IS-1151)
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test",
            "usagePrincipal": "bibliotheque_mediatheque",
            "parcelles": ["PARCELLE_001"],
            "adressePrincipale": "92040_0000_9999",
        }

        # WHEN
        site = SiteCreate.model_validate(payload)

        # THEN
        assert site.usage_principal.value == "bibliotheque_mediatheque"

    def test_site_create_rejects_removed_usage_key(self):
        """
        GIVEN: Un payload SiteCreate avec un usage supprimé (IS-1151 — fusion vers
               AUTRE_ETABLISSEMENT_SCOLAIRE)
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {
            "opId": "123456789",
            "nom": "Site Test",
            "usagePrincipal": "MAISON_FAMILIALE_RURALE",
            "parcelles": ["PARCELLE_001"],
            "adressePrincipale": "92040_0000_9999",
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            SiteCreate.model_validate(payload)

        assert "usagePrincipal" in str(exc_info.value)


class TestSiteResponse:
    """Tests pour SiteResponse"""

    def test_site_response_with_new_fields(self):
        """
        GIVEN: Un dictionnaire représentant un site avec les nouveaux champs
        WHEN: Validation du schéma SiteResponse
        THEN: Validation réussit et les champs sont présents
        """
        payload = {
            "id": "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
            "opId": "123456789",
            "nom": "Site Test",
            "est_verifie": True,
            "estIncomplet": False,
            "estNonLocalise": False,
            "adresseImport": {
                "label": "123 Rue de l'Import",
                "codePostal": "75001",
                "nomCommune": "Paris",
            },
            "parcellesImport": "PARCELLE_ABC",
            "parcelles": [{"referenceCadastrale": "PARCELLE_001"}],
        }

        # WHEN
        site = SiteResponse.model_validate(payload)

        # THEN
        assert site.est_non_localise is False
        assert site.adresse_import.label == "123 Rue de l'Import"
        assert site.adresse_import.code_postal == "75001"
        assert site.adresse_import.nom_commune == "Paris"
        assert site.parcelles_import == "PARCELLE_ABC"
        assert len(site.parcelles) == 1
        assert site.parcelles[0].reference_cadastrale == "PARCELLE_001"


class TestSiteUpdate:
    """Tests pour SiteUpdate"""

    def test_site_update_with_parcelles_only(self):
        """
        GIVEN: Un payload SiteUpdate avec uniquement les parcelles
        WHEN: Validation du schéma
        THEN: Validation réussit : l'emprise n'est plus un champ d'entrée, elle
              est recalculée côté backend à partir des parcelles
        """
        payload = {
            "parcelles": ["PARCELLE_UPDATE_001"],
        }

        # WHEN
        update = SiteUpdate.model_validate(payload)

        # THEN
        assert update.parcelles == ["PARCELLE_UPDATE_001"]
        assert "emprise" not in SiteUpdate.model_fields

    def test_site_update_omitted_parcelles_keeps_them_unchanged(self):
        """
        GIVEN: Un payload SiteUpdate sans parcelles
        WHEN: Validation du schéma
        THEN: Validation réussit ; le champ omis ne fait pas partie des
              modifications (les parcelles restent inchangées)
        """
        # WHEN
        update = SiteUpdate.model_validate({"nom": "Nouveau nom"})

        # THEN
        assert update.parcelles is None
        assert "parcelles" not in update.model_dump(exclude_unset=True)

    def test_site_update_explicit_null_nom_fails(self):
        """
        GIVEN: Un payload SiteUpdate avec nom=null explicite
        WHEN: Validation du schéma
        THEN: ValidationError : le nom d'un site est obligatoire, il peut être
              omis (inchangé) mais jamais vidé
        """
        # WHEN / THEN
        with pytest.raises(ValidationError) as excinfo:
            SiteUpdate.model_validate({"nom": None, "usagePrincipal": "ecole"})

        assert "Le nom ne peut pas être null" in str(excinfo.value)

    def test_site_update_omitted_nom_keeps_it_unchanged(self):
        """
        GIVEN: Un payload SiteUpdate sans nom
        WHEN: Validation du schéma
        THEN: Validation réussit ; le champ omis ne fait pas partie des
              modifications
        """
        # WHEN
        update = SiteUpdate.model_validate({"usagePrincipal": "ecole"})

        # THEN
        assert update.nom is None
        assert "nom" not in update.model_dump(exclude_unset=True)

    def test_site_update_explicit_null_parcelles_fails(self):
        """
        GIVEN: Un payload SiteUpdate avec parcelles=null
        WHEN: Validation du schéma
        THEN: ValidationError : les parcelles ne peuvent pas être vidées via
              l'API (seul l'import en masse crée des sites sans parcelle)
        """
        # WHEN / THEN
        with pytest.raises(ValidationError) as excinfo:
            SiteUpdate.model_validate({"parcelles": None})

        assert "Les parcelles ne peuvent pas être null" in str(excinfo.value)

    def test_site_update_empty_parcelles_fails(self):
        """
        GIVEN: Un payload SiteUpdate avec une liste de parcelles vide
        WHEN: Validation du schéma
        THEN: ValidationError (min_length=1)
        """
        # WHEN / THEN
        with pytest.raises(ValidationError):
            SiteUpdate.model_validate({"parcelles": []})
