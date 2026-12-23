from datetime import date
import json
import uuid

from pydantic import ValidationError
import pytest

from app.enums.hpe_status import HpeStatusEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.schemas.batiment import (
    BatimentCreate,
    BatimentHpeDataBase,
    BatimentResponse,
    BatimentUpdate,
)

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.batiment_rnb import BatimentRNBFactory


class TestBatimentResponseSchema:
    def test_batiment_response(self):
        batiment_id = uuid.uuid4()
        site_id = uuid.uuid4()

        batiment = BatimentFactory.build(
            id=batiment_id,
            site_id=site_id,
        )

        rnb1 = BatimentRNBFactory.build(batiment_id=batiment_id)
        rnb2 = BatimentRNBFactory.build(batiment_id=batiment_id)

        batiment.batiment_rnbs = [rnb1, rnb2]

        instance = BatimentResponse.model_validate(batiment)

        response = instance.model_dump(mode="json", by_alias=True)
        assert response == {
            "id": str(batiment_id),
            "siteId": str(site_id),
            "nom": batiment.nom,
            "usagePrincipal": "ecole",
            "anneeConstruction": 1980,
            "sirenProprietaire": batiment.siren_proprietaire,
            "sirenOccupant": batiment.siren_occupant,
            "raisonSocialeProprietaire": None,
            "raisonSocialeOccupant": None,
            "estOccupationTotale": True,
            "surfacePlancher": 100,
            "surfaceChauffee": None,
            "surfaceRefroidie": None,
            "estChauffeRefroidi": True,
            "adressePrincipale": {
                "cleInteropBan": batiment.adresse_principale.cle_interop_ban,
                "codeInsee": "75056",
                "codePostal": "75001",
                "nomCommune": "Paris",
                "nomVoie": batiment.adresse_principale.nom_voie,
                "numero": int(batiment.adresse_principale.numero),
                "rep": None,
                "nomLieuDit": None,
                "position": {
                    "type": "Point",
                    "coordinates": [2.4255611, 48.8481729],
                },
            },
            "adresseImport": None,
            "adresseManuelle": None,
            "rnbsImport": None,
            "rnbs": [
                {"rnbId": rnb1.rnb_id},
                {"rnbId": rnb2.rnb_id},
            ],
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [
                            [-1.176199573286626, 45.7599782371272],
                            [-1.176344131964271, 45.75996476480744],
                            [-1.176323509201114, 45.75981132982842],
                            [-1.17617475679635, 45.759820448783486],
                            [-1.176199573286626, 45.7599782371272],
                        ]
                    ]
                ],
            },
            "hpe": {
                "niveauHpe": "non_renseigne",
                "referenceAudit": None,
                "dateRealisationAudit": None,
                "dateEnvisageeAtteinteHpe": None,
                "dateAtteinteHpe": None,
            },
        }


class TestBatimentUpdateSchema:
    def test_batiment_update(self):
        batiment_id = uuid.uuid4()
        site_id = uuid.uuid4()

        batiment = BatimentFactory.build(
            id=batiment_id,
            site_id=site_id,
        )

        rnb1 = BatimentRNBFactory.build(batiment_id=batiment_id)
        rnb2 = BatimentRNBFactory.build(batiment_id=batiment_id)

        batiment.batiment_rnbs = [rnb1, rnb2]

        new_adresse = AdresseFactory.build()

        payload = {
            "nom": "New name",
            "usagePrincipal": "autres",
            "anneeConstruction": 1900,
            "sirenProprietaire": "987654321",
            "sirenOccupant": "987654321",
            "estOccupationTotale": False,
            "surfacePlancher": 25,
            "estChauffeRefroidi": False,
            "adressePrincipale": new_adresse.cle_interop_ban,
        }

        instance = BatimentUpdate.model_validate_json(json.dumps(payload))

        result = instance.model_dump(exclude_unset=True)

        assert result == {
            "nom": "New name",
            "usage_principal": UsageBatimentEnum.autres,
            "annee_construction": 1900,
            "siren_proprietaire": "987654321",
            "siren_occupant": "987654321",
            "est_occupation_totale": False,
            "surface_plancher": 25,
            "est_chauffe_refroidi": False,
            "adresse_principale": new_adresse.cle_interop_ban,
        }

    def test_batiment_update_emprise_and_rnbs(self):
        """
        GIVEN: Un payload BatimentUpdate avec emprise et rnbs
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            "rnbs": ["RNB_UPDATE_001", "RNB_UPDATE_002"],
        }

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.emprise is not None
        assert update.rnbs == ["RNB_UPDATE_001", "RNB_UPDATE_002"]


class TestBatimentCreateMandatoryFields:
    """Test des champs obligatoires pour BatimentCreate"""

    def test_batiment_create_with_only_mandatory_fields(self):
        """
        GIVEN: Un payload BatimentCreate avec UNIQUEMENT les champs obligatoires
        WHEN: Validation du schéma
        THEN: Validation réussit (adresse_principale est optionnel)
        """
        # GIVEN
        payload = {
            "nom": "Bâtiment Test Minimal",
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [
                            [-1.176199573286626, 45.7599782371272],
                            [-1.176344131964271, 45.75996476480744],
                            [-1.176323509201114, 45.75981132982842],
                            [-1.17617475679635, 45.759820448783486],
                            [-1.176199573286626, 45.7599782371272],
                        ]
                    ]
                ],
            },
            "rnbs": ["RNB_TEST_001"],
        }

        # WHEN
        batiment = BatimentCreate.model_validate(payload)

        # THEN
        assert batiment.nom == "Bâtiment Test Minimal"
        assert batiment.emprise is not None
        assert len(batiment.rnbs) == 1
        assert batiment.rnbs[0] == "RNB_TEST_001"
        # Optionnels
        assert batiment.adresse_principale is None
        assert batiment.usage_principal is None
        assert batiment.annee_construction is None

    def test_batiment_create_missing_nom_fails(self):
        """
        GIVEN: Un payload BatimentCreate sans le champ obligatoire 'nom'
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {
            # "nom": manquant
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            "rnbs": ["RNB_001"],
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentCreate.model_validate(payload)

        assert "nom" in str(exc_info.value)

    def test_batiment_create_missing_emprise_fails(self):
        """
        GIVEN: Un payload BatimentCreate sans le champ obligatoire 'emprise'
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {
            "nom": "Bâtiment Test",
            # "emprise": manquant
            "rnbs": ["RNB_001"],
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentCreate.model_validate(payload)

        assert "emprise" in str(exc_info.value)

    def test_batiment_create_empty_rnbs_fails(self):
        """
        GIVEN: Un payload BatimentCreate avec rnbs vide (min_length=1)
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {
            "nom": "Bâtiment Test",
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            "rnbs": [],  # vide !
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentCreate.model_validate(payload)

        assert "rnbs" in str(exc_info.value)

    def test_batiment_create_without_adresse_principale_succeeds(self):
        """
        GIVEN: Un payload BatimentCreate sans adressePrincipale (optionnel)
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "nom": "Bâtiment Sans Adresse",
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            "rnbs": ["RNB_001"],
            # "adressePrincipale": absent (optionnel)
        }

        # WHEN
        batiment = BatimentCreate.model_validate(payload)

        # THEN
        assert batiment.nom == "Bâtiment Sans Adresse"
        assert batiment.adresse_principale is None


class TestBatimentUpdateOptionalFields:
    """Test des champs optionnels pour BatimentUpdate (PATCH semantics)"""

    def test_batiment_update_with_empty_payload(self):
        """
        GIVEN: Un payload BatimentUpdate vide (partial update)
        WHEN: Validation du schéma
        THEN: Validation réussit (tous les champs sont optionnels)
        """
        # GIVEN
        payload = {}

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN - Tous les champs sont None
        assert update.nom is None
        assert update.usage_principal is None
        assert update.annee_construction is None
        assert update.siren_proprietaire is None

    def test_batiment_update_with_nom_only(self):
        """
        GIVEN: Un payload BatimentUpdate avec uniquement 'nom'
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "nom": "Nouveau Nom Bâtiment",
        }

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.nom == "Nouveau Nom Bâtiment"
        # Autres champs restent None
        assert update.usage_principal is None
        assert update.annee_construction is None

    def test_batiment_update_explicit_null_nom_fails(self):
        """
        GIVEN: Un payload BatimentUpdate avec nom=null explicite
        WHEN: Validation du schéma
        THEN: ValidationError levée (nom ne peut pas être null)
        """
        # GIVEN
        payload = {
            "nom": None,  # null explicite
            "usagePrincipal": "ecole",
        }

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentUpdate.model_validate(payload)

        assert "nom" in str(exc_info.value).lower()
        assert "null" in str(exc_info.value).lower()

    def test_batiment_update_with_all_optional_fields(self):
        """
        GIVEN: Un payload BatimentUpdate avec plusieurs champs optionnels
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "nom": "Bâtiment Complet",
            "usagePrincipal": "administratif",
            "anneeConstruction": 1990,
            "sirenProprietaire": "123456789",
            "surfacePlancher": 250.0,
        }

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.nom == "Bâtiment Complet"
        assert update.usage_principal.value == "administratif"
        assert update.annee_construction == 1990
        assert update.siren_proprietaire == "123456789"
        assert update.surface_plancher == 250.0

    def test_batiment_update_accepts_new_usage_key(self):
        """
        GIVEN: Un payload BatimentUpdate avec un nouvel usage (IS-1151)
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {"usagePrincipal": "restauration_collective"}

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.usage_principal.value == "restauration_collective"

    def test_batiment_update_rejects_removed_usage_key(self):
        """
        GIVEN: Un payload BatimentUpdate avec un usage supprimé (IS-1151)
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        # GIVEN
        payload = {"usagePrincipal": "INSTITUT_MEDICO_EDUCATIF"}

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentUpdate.model_validate(payload)

        assert "usagePrincipal" in str(exc_info.value)


class TestBatimentSurfaceValidation:
    """
    Tests unitaires pour la gestion des surfaces (NULL vs 0.0).

    Teste la distinction entre:
    - NULL = surface inconnue
    - 0.0 = surface nulle (aucune surface)
    - Valeur positive = surface connue
    """

    def test_negative_surface_rejected(self):
        """
        GIVEN: Un payload avec surface_plancher < 0
        WHEN: Le schéma Pydantic valide les données
        THEN: ValidationError doit être levée
        """
        # GIVEN & WHEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentCreate(
                nom="Test",
                emprise={
                    "type": "MultiPolygon",
                    "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
                },
                rnbs=["RNB_001"],
                surface_plancher=-100.0,  # Surface négative invalide
            )

        # THEN
        errors = exc_info.value.errors()
        assert any(error["loc"] == ("surface_plancher",) for error in errors)

    def test_null_surface_accepted(self):
        """
        GIVEN: Un payload avec surface_plancher = None
        WHEN: Le schéma Pydantic valide les données
        THEN: Validation doit réussir (surface inconnue)
        """
        # GIVEN & WHEN
        batiment = BatimentCreate(
            nom="Test",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_001"],
            surface_plancher=None,  # Surface inconnue
        )

        # THEN
        assert batiment.surface_plancher is None

    def test_zero_surface_normalized_to_none(self):
        """
        GIVEN: Un payload avec surface_plancher = 0.0
        WHEN: Le schéma Pydantic valide les données
        THEN: surface_plancher est normalisé à None (0 = non renseignée)
        """
        # GIVEN & WHEN
        batiment = BatimentCreate(
            nom="Test",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_001"],
            surface_plancher=0.0,  # Treated as not filled in
        )

        # THEN
        assert batiment.surface_plancher is None

    def test_positive_surface_accepted(self):
        """
        GIVEN: Un payload avec surface_plancher > 0
        WHEN: Le schéma Pydantic valide les données
        THEN: Validation doit réussir
        """
        # GIVEN & WHEN
        batiment = BatimentCreate(
            nom="Test",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_001"],
            surface_plancher=150.5,  # Surface connue
        )

        # THEN
        assert batiment.surface_plancher == 150.5


class TestBatimentHpeDataSchema:
    """Tests pour le schema BatimentHpeData"""

    def test_hpe_data_en_cours_valid(self):
        """
        GIVEN: Données HPE avec statut 'en_cours' et tous les champs requis
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        hpe_data = {
            "niveauHpe": "en_cours",
            "referenceAudit": "AUDIT-2024-001",
            "dateRealisationAudit": "2024-01-15",
            "dateEnvisageeAtteinteHpe": "2025-06-30",
        }

        # WHEN
        hpe = BatimentHpeDataBase.model_validate(hpe_data)

        # THEN
        assert hpe.niveau_hpe == HpeStatusEnum.en_cours
        assert hpe.reference_audit == "AUDIT-2024-001"
        assert hpe.date_realisation_audit is not None
        assert hpe.date_envisagee_atteinte_hpe is not None
        assert hpe.date_atteinte_hpe is None

    def test_hpe_data_atteint_valid(self):
        """
        GIVEN: Données HPE avec statut 'atteint' et date_atteinte_hpe
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        hpe_data = {
            "niveauHpe": "atteint",
            "dateAtteinteHpe": "2025-01-10T00:00:00Z",
        }

        # WHEN
        hpe = BatimentHpeDataBase.model_validate(hpe_data)

        # THEN
        assert hpe.niveau_hpe == HpeStatusEnum.atteint
        assert hpe.date_atteinte_hpe is not None
        assert hpe.reference_audit is None

    def test_hpe_data_non_renseigne_valid(self):
        """
        GIVEN: Données HPE avec statut 'non_renseigne'
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        hpe_data = {
            "niveauHpe": "non_renseigne",
        }

        # WHEN
        hpe = BatimentHpeDataBase.model_validate(hpe_data)

        # THEN
        assert hpe.niveau_hpe == HpeStatusEnum.non_renseigne

    def test_hpe_data_non_atteint_valid(self):
        """
        GIVEN: Données HPE avec statut 'non_atteint'
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        hpe_data = {
            "niveauHpe": "non_atteint",
        }

        # WHEN
        hpe = BatimentHpeDataBase.model_validate(hpe_data)

        # THEN
        assert hpe.niveau_hpe == HpeStatusEnum.non_atteint


class TestBatimentUpdateHpeValidation:
    """Tests pour la validation HPE dans BatimentUpdate"""

    def test_update_with_hpe_en_cours_complete(self):
        """
        GIVEN: Update avec HPE statut 'en_cours' et tous les champs requis
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "hpe": {
                "niveauHpe": "en_cours",
                "referenceAudit": "AUDIT-2024-001",
                "dateRealisationAudit": "2024-01-15",
                "dateEnvisageeAtteinteHpe": "2025-06-30",
            }
        }

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.hpe is not None
        assert update.hpe.niveau_hpe == HpeStatusEnum.en_cours

    def test_update_with_hpe_atteint_complete(self):
        """
        GIVEN: Update avec HPE statut 'atteint' et date_atteinte_hpe
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            "hpe": {
                "niveauHpe": "atteint",
                "dateAtteinteHpe": "2025-01-10T00:00:00Z",
            }
        }

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.hpe is not None
        assert update.hpe.niveau_hpe == HpeStatusEnum.atteint

    def test_update_with_hpe_en_cours_without_details(self):
        """
        GIVEN: Update avec HPE statut 'en_cours' sans référence d'audit ni dates
        WHEN: Validation du schéma
        THEN: Validation réussit, les détails restent None
        """
        # GIVEN
        payload = {"hpe": {"niveauHpe": "en_cours"}}

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.hpe is not None
        assert update.hpe.niveau_hpe == HpeStatusEnum.en_cours
        assert update.hpe.reference_audit is None
        assert update.hpe.date_realisation_audit is None
        assert update.hpe.date_envisagee_atteinte_hpe is None

    def test_update_with_hpe_atteint_without_date(self):
        """
        GIVEN: Update avec HPE statut 'atteint' sans date_atteinte_hpe
        WHEN: Validation du schéma
        THEN: Validation réussit, la date reste None
        """
        # GIVEN
        payload = {"hpe": {"niveauHpe": "atteint"}}

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.hpe is not None
        assert update.hpe.niveau_hpe == HpeStatusEnum.atteint
        assert update.hpe.date_atteinte_hpe is None

    def test_update_with_hpe_null(self):
        """
        GIVEN: Update avec hpe: null explicite
        WHEN: Validation du schéma
        THEN: Validation réussit (hpe = None)
        """
        # GIVEN
        payload = {
            "hpe": None,
        }

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.hpe is None

    def test_update_without_hpe_field(self):
        """
        GIVEN: Update sans champ hpe
        WHEN: Validation du schéma
        THEN: Validation réussit (hpe = None par défaut)
        """
        # GIVEN
        payload = {
            "nom": "Nouveau nom",
        }

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.hpe is None


class TestBatimentResponseWithHpe:
    """Tests pour BatimentResponse incluant les champs HPE"""

    def test_batiment_response_with_hpe_en_cours(self):
        """
        GIVEN: Un batiment avec des données HPE 'en_cours'
        WHEN: Conversion en BatimentResponse
        THEN: Les champs HPE sont inclus dans la réponse
        """
        # GIVEN
        batiment_id = uuid.uuid4()
        site_id = uuid.uuid4()

        batiment = BatimentFactory.build(
            id=batiment_id,
            site_id=site_id,
            niveau_hpe="en_cours",
            reference_audit="AUDIT-2024-001",
            date_realisation_audit=date(2024, 1, 15),
            date_envisagee_atteinte_hpe=date(2025, 6, 30),
        )

        rnb1 = BatimentRNBFactory.build(batiment_id=batiment_id)
        batiment.batiment_rnbs = [rnb1]

        # WHEN
        response = BatimentResponse.model_validate(batiment)

        # THEN
        assert response.hpe is not None
        assert response.hpe.niveau_hpe == HpeStatusEnum.en_cours
        assert response.hpe.reference_audit == "AUDIT-2024-001"

    def test_batiment_response_with_hpe_atteint(self):
        """
        GIVEN: Un batiment avec des données HPE 'atteint'
        WHEN: Conversion en BatimentResponse
        THEN: Les champs HPE sont inclus dans la réponse
        """
        # GIVEN
        batiment_id = uuid.uuid4()
        site_id = uuid.uuid4()

        batiment = BatimentFactory.build(
            id=batiment_id,
            site_id=site_id,
            niveau_hpe="atteint",
            date_atteinte_hpe=date(2025, 1, 10),
        )

        rnb1 = BatimentRNBFactory.build(batiment_id=batiment_id)
        batiment.batiment_rnbs = [rnb1]

        # WHEN
        response = BatimentResponse.model_validate(batiment)

        # THEN
        assert response.hpe is not None
        assert response.hpe.niveau_hpe == HpeStatusEnum.atteint
        assert response.hpe.date_atteinte_hpe is not None

    def test_batiment_response_with_hpe_non_renseigne(self):
        """
        GIVEN: Un batiment avec statut HPE 'non_renseigne'
        WHEN: Conversion en BatimentResponse
        THEN: Les champs HPE sont inclus avec statut non_renseigne
        """
        # GIVEN
        batiment_id = uuid.uuid4()
        site_id = uuid.uuid4()

        batiment = BatimentFactory.build(
            id=batiment_id,
            site_id=site_id,
            niveau_hpe="non_renseigne",
        )

        rnb1 = BatimentRNBFactory.build(batiment_id=batiment_id)
        batiment.batiment_rnbs = [rnb1]

        # WHEN
        response = BatimentResponse.model_validate(batiment)

        # THEN
        assert response.hpe is not None
        assert response.hpe.niveau_hpe == HpeStatusEnum.non_renseigne


class TestBatimentCsvInjectionRejection:
    """Input-layer rejection for CSV / Excel formula injection attempts."""

    BASE_CREATE_PAYLOAD = {
        "nom": "Bâtiment Légitime",
        "emprise": {
            "type": "MultiPolygon",
            "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
        },
        "rnbs": ["RNB_001"],
    }

    MALICIOUS_VALUES = [
        '=HYPERLINK("file:///etc/hosts","Ouvrir fichier")',
        "+cmd|' /c calc'!A0",
        "-2+3+cmd",
        "@SUM(A1:A10)",
        "\tinjected",
        "\rinjected",
    ]

    @pytest.mark.parametrize("malicious_value", MALICIOUS_VALUES)
    @pytest.mark.parametrize(
        "field",
        ["nom", "sirenOccupant", "idMetier"],
    )
    def test_batiment_create_rejects_formula_injection(self, field, malicious_value):
        """
        GIVEN: Un payload BatimentCreate avec une formule Excel dans un champ texte
        WHEN: Validation du schéma
        THEN: ValidationError levée par notre BeforeValidator sur le champ ciblé.
        """
        # GIVEN
        payload = {**self.BASE_CREATE_PAYLOAD, field: malicious_value}

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentCreate.model_validate(payload)

        errors = exc_info.value.errors()
        assert any(
            err["type"] == "value_error" and err["loc"][-1] == field for err in errors
        ), f"No value_error on field {field} in {errors!r}"

    @pytest.mark.parametrize("malicious_value", MALICIOUS_VALUES)
    @pytest.mark.parametrize("field", ["nom", "sirenOccupant"])
    def test_batiment_update_rejects_formula_injection(self, field, malicious_value):
        """
        GIVEN: Un payload BatimentUpdate avec une formule Excel dans un champ texte
        WHEN: Validation du schéma
        THEN: ValidationError levée par notre BeforeValidator sur le champ ciblé.
        """
        # GIVEN
        payload = {field: malicious_value}

        # WHEN / THEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentUpdate.model_validate(payload)

        errors = exc_info.value.errors()
        assert any(
            err["type"] == "value_error" and err["loc"][-1] == field for err in errors
        ), f"No value_error on field {field} in {errors!r}"

    def test_batiment_update_still_rejects_explicit_null_nom(self):
        """
        GIVEN: Un payload BatimentUpdate avec nom=null explicite
        WHEN: Validation du schéma
        THEN: Le validateur métier existant prime toujours (régression guard)
        """
        # GIVEN
        payload = {"nom": None}

        # WHEN / THEN
        with pytest.raises(ValidationError, match="ne peut pas être null"):
            BatimentUpdate.model_validate(payload)

    def test_batiment_create_accepts_legitimate_text(self):
        """
        GIVEN: Un payload BatimentCreate avec des valeurs textuelles légitimes
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        # GIVEN
        payload = {
            **self.BASE_CREATE_PAYLOAD,
            "nom": "École Marcel Cachin",
            "sirenOccupant": "123456789",
            "idMetier": "BAT-2024-001",
        }

        # WHEN
        batiment = BatimentCreate.model_validate(payload)

        # THEN
        assert batiment.nom == "École Marcel Cachin"
        assert batiment.siren_occupant == "123456789"
        assert batiment.id_metier == "BAT-2024-001"

    def test_batiment_create_accepts_embedded_trigger_chars(self):
        """
        GIVEN: Un payload où le caractère = apparaît au milieu de la valeur
        WHEN: Validation du schéma
        THEN: Validation réussit (seul le caractère de tête est interdit)
        """
        # GIVEN
        payload = {
            **self.BASE_CREATE_PAYLOAD,
            "nom": "Société A=B",
        }

        # WHEN
        batiment = BatimentCreate.model_validate(payload)

        # THEN
        assert batiment.nom == "Société A=B"


class TestBatimentSirenFormatValidation:
    """SIREN format validation on BatimentCreate / BatimentUpdate."""

    BASE_CREATE_PAYLOAD = {
        "nom": "Bâtiment Test",
        "emprise": {
            "type": "MultiPolygon",
            "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
        },
        "rnbs": ["RNB_001"],
    }

    @pytest.mark.parametrize(
        "field",
        ["sirenOccupant", "sirenProprietaire"],
    )
    @pytest.mark.parametrize(
        "valid_siren",
        ["123456789", "U12345678"],
    )
    def test_create_accepts_valid_siren(self, field: str, valid_siren: str):
        """
        GIVEN a BatimentCreate payload with a well-formed SIREN
        WHEN the schema is validated
        THEN validation succeeds.
        """
        # GIVEN
        payload = {**self.BASE_CREATE_PAYLOAD, field: valid_siren}

        # WHEN
        batiment = BatimentCreate.model_validate(payload)

        # THEN
        snake_field = (
            "siren_occupant" if field == "sirenOccupant" else "siren_proprietaire"
        )
        assert getattr(batiment, snake_field) == valid_siren

    @pytest.mark.parametrize(
        "field",
        ["sirenOccupant", "sirenProprietaire"],
    )
    @pytest.mark.parametrize(
        "invalid_siren",
        ["12345", "12345678", "1234567890", "ABCDEFGHI", "U1234567"],
    )
    def test_create_rejects_invalid_siren_format(self, field: str, invalid_siren: str):
        """
        GIVEN a BatimentCreate payload with a malformed SIREN
        WHEN the schema is validated
        THEN a Pydantic error names the field and its stable code.
        """
        # GIVEN
        payload = {**self.BASE_CREATE_PAYLOAD, field: invalid_siren}

        # WHEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentCreate.model_validate(payload)

        # THEN
        errors = exc_info.value.errors()
        assert errors[0]["type"] == "value_error.siren_format"
        assert errors[0]["loc"] == (field,)
        assert "9 chiffres" in errors[0]["msg"]

    @pytest.mark.parametrize("field", ["sirenOccupant", "sirenProprietaire"])
    def test_create_normalizes_empty_siren_to_none(self, field: str):
        """
        GIVEN a BatimentCreate payload with siren field set to empty string
        WHEN  the schema is validated
        THEN  the field is normalized to None so that the absence of a SIREN
              has a single canonical representation in the model.
        """
        # GIVEN
        payload = {**self.BASE_CREATE_PAYLOAD, field: ""}

        # WHEN
        batiment = BatimentCreate.model_validate(payload)

        # THEN
        snake_field = (
            "siren_occupant" if field == "sirenOccupant" else "siren_proprietaire"
        )
        assert getattr(batiment, snake_field) is None

    @pytest.mark.parametrize(
        "invalid_siren",
        ["bad", "1234"],
    )
    def test_update_rejects_invalid_siren(self, invalid_siren: str):
        """
        GIVEN a BatimentUpdate payload with a malformed SIREN
        WHEN the schema is validated
        THEN a Pydantic error names the field and its stable code.
        """
        # GIVEN
        payload = {"sirenOccupant": invalid_siren}

        # WHEN
        with pytest.raises(ValidationError) as exc_info:
            BatimentUpdate.model_validate(payload)

        # THEN
        errors = exc_info.value.errors()
        assert errors[0]["type"] == "value_error.siren_format"
        assert errors[0]["loc"] == ("sirenOccupant",)
        assert "9 chiffres" in errors[0]["msg"]

    def test_update_accepts_valid_siren_proprietaire(self):
        """
        GIVEN a BatimentUpdate payload with a valid siren_proprietaire
        WHEN the schema is validated
        THEN validation succeeds and the field is exposed.
        """
        # GIVEN
        payload = {"sirenProprietaire": "237500079"}

        # WHEN
        update = BatimentUpdate.model_validate(payload)

        # THEN
        assert update.siren_proprietaire == "237500079"


class TestBatimentSurfaceChauffeeValidation:
    """Tests unitaires pour la validation de la surface chauffée."""

    BASE_CREATE_PAYLOAD = {
        "nom": "Bâtiment Test",
        "emprise": {
            "type": "MultiPolygon",
            "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
        },
        "rnbs": ["RNB_001"],
    }

    # ── BatimentCreate ────────────────────────────────────────────────

    def test_create_surface_chauffee_negative_rejected(self):
        """
        GIVEN: Un payload BatimentCreate avec surface_chauffee < 0
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        with pytest.raises(ValidationError) as exc_info:
            BatimentCreate(
                **self.BASE_CREATE_PAYLOAD,
                surface_plancher=200.0,
                surface_chauffee=-50.0,
            )
        errors = exc_info.value.errors()
        assert any(error["loc"] == ("surface_chauffee",) for error in errors)

    def test_create_surface_chauffee_zero_accepted(self):
        """
        GIVEN: Un payload avec surface_chauffee = 0.0
        WHEN: Le schéma Pydantic valide les données
        THEN: surface_chauffee = 0 (0 = aucune surface chauffée, info valide)
        """
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=200.0,
            surface_chauffee=0.0,
        )
        assert batiment.surface_chauffee == 0.0

    def test_create_surface_chauffee_null_accepted(self):
        """
        GIVEN: Un payload sans surface_chauffee
        WHEN: Validation du schéma
        THEN: Validation réussit (champ facultatif)
        """
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=200.0,
        )
        assert batiment.surface_chauffee is None

    def test_create_surface_chauffee_lte_plancher_accepted(self):
        """
        GIVEN: surface_chauffee = 190 <= surface_plancher = 200
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=200.0,
            surface_chauffee=190.0,
        )
        assert batiment.surface_chauffee == 190.0
        assert batiment.surface_plancher == 200.0

    def test_create_surface_chauffee_equal_plancher_accepted(self):
        """
        GIVEN: surface_chauffee = 200 == surface_plancher = 200
        WHEN: Validation du schéma
        THEN: Validation réussit (égalité autorisée)
        """
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=200.0,
            surface_chauffee=200.0,
        )
        assert batiment.surface_chauffee == 200.0

    def test_create_surface_chauffee_gt_plancher_accepted_by_the_schema(self):
        """
        GIVEN: surface_chauffee = 250 > surface_plancher = 200
        WHEN: Validation du schéma
        THEN: Le schéma accepte : la règle croisée est au service, qui la refuse
              avec le loc du champ (voir test_batiment_update_core).
        """
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=200.0,
            surface_chauffee=250.0,
        )
        assert batiment.surface_chauffee == 250.0

    # ── BatimentUpdate ────────────────────────────────────────────────

    def test_update_surface_chauffee_zero_accepted(self):
        """
        GIVEN: Un payload BatimentUpdate avec surface_chauffee = 0
        WHEN: Validation du schéma
        THEN: surface_chauffee = 0 (0 = aucune surface chauffée)
        """
        update = BatimentUpdate.model_validate({"surfaceChauffee": 0})
        assert update.surface_chauffee == 0.0

    def test_update_surface_chauffee_null_accepted(self):
        """
        GIVEN: Un payload BatimentUpdate avec surfaceChauffee = None
        WHEN: Validation du schéma
        THEN: surface_chauffee = None (suppression de la surface chauffée)
        """
        update = BatimentUpdate.model_validate({"surfaceChauffee": None})
        assert update.surface_chauffee is None

    def test_update_surface_chauffee_negative_rejected(self):
        """
        GIVEN: Un payload BatimentUpdate avec surface_chauffee < 0
        WHEN: Validation du schéma
        THEN: ValidationError levée
        """
        with pytest.raises(ValidationError) as exc_info:
            BatimentUpdate.model_validate({"surfaceChauffee": -10})
        errors = exc_info.value.errors()
        assert any(error["loc"] == ("surfaceChauffee",) for error in errors)

    def test_update_surface_chauffee_lte_plancher_both_provided_accepted(self):
        """
        GIVEN: surface_chauffee = 150, surface_plancher = 200 (both in payload)
        WHEN: Validation du schéma
        THEN: Validation réussit
        """
        update = BatimentUpdate.model_validate(
            {
                "surfacePlancher": 200.0,
                "surfaceChauffee": 150.0,
            }
        )
        assert update.surface_chauffee == 150.0

    def test_update_surface_chauffee_gt_plancher_both_provided_accepted(self):
        """
        GIVEN: surface_chauffee = 250, surface_plancher = 200 (both in payload)
        WHEN: Validation du schéma
        THEN: Le schéma accepte : le service refuse avec le loc du champ
              (voir test_batiment_update_core).
        """
        update = BatimentUpdate.model_validate(
            {
                "surfacePlancher": 200.0,
                "surfaceChauffee": 250.0,
            }
        )
        assert update.surface_chauffee == 250.0

    def test_update_surface_chauffee_equal_plancher_accepted(self):
        """
        GIVEN: surface_chauffee = 200 == surface_plancher = 200 (both in payload)
        WHEN: Validation du schéma
        THEN: Validation réussit (égalité autorisée)
        """
        update = BatimentUpdate.model_validate(
            {
                "surfacePlancher": 200.0,
                "surfaceChauffee": 200.0,
            }
        )
        assert update.surface_chauffee == 200.0

    def test_update_surface_chauffee_only_no_cross_validation_in_schema(self):
        """
        GIVEN: Seul surface_chauffee est fourni (pas de surface_plancher)
        WHEN: Validation du schéma
        THEN: Validation réussit (la validation croisée est faite au niveau service)
        """
        update = BatimentUpdate.model_validate({"surfaceChauffee": 150.0})
        assert update.surface_chauffee == 150.0
        assert update.surface_plancher is None


class TestBatimentSurfaceRounding:
    """Tests unitaires pour l'arrondi des surfaces à deux décimales."""

    BASE_CREATE_PAYLOAD = {
        "nom": "Bâtiment Test",
        "emprise": {
            "type": "MultiPolygon",
            "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
        },
        "rnbs": ["RNB_001"],
    }

    # ── BatimentCreate ────────────────────────────────────────────────

    def test_create_surface_plancher_rounded_to_two_decimals(self):
        """
        GIVEN: Un payload BatimentCreate avec surface_plancher = 1200.567
        WHEN: Validation du schéma
        THEN: surface_plancher est arrondie à 1200.57
        """
        # GIVEN / WHEN
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=1200.567,
        )

        # THEN
        assert batiment.surface_plancher == 1200.57

    def test_create_surface_chauffee_rounded_to_two_decimals(self):
        """
        GIVEN: Un payload BatimentCreate avec surface_chauffee = 100.126
        WHEN: Validation du schéma
        THEN: surface_chauffee est arrondie à 100.13
        """
        # GIVEN / WHEN
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=1200.0,
            surface_chauffee=100.126,
        )

        # THEN
        assert batiment.surface_chauffee == 100.13

    def test_create_surface_plancher_two_decimals_unchanged(self):
        """
        GIVEN: Un payload BatimentCreate avec surface_plancher déjà à 2 décimales
        WHEN: Validation du schéma
        THEN: La valeur est conservée telle quelle
        """
        # GIVEN / WHEN
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=1200.56,
        )

        # THEN
        assert batiment.surface_plancher == 1200.56

    def test_create_tiny_surface_plancher_rounds_to_none(self):
        """
        GIVEN: Un payload BatimentCreate avec surface_plancher = 0.004
        WHEN: Validation du schéma
        THEN: L'arrondi donne 0.00 → normalisé à None (0 = non renseignée)
        """
        # GIVEN / WHEN
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=0.004,
        )

        # THEN
        assert batiment.surface_plancher is None

    def test_create_tiny_surface_chauffee_rounds_to_zero(self):
        """
        GIVEN: Un payload BatimentCreate avec surface_chauffee = 0.004
        WHEN: Validation du schéma
        THEN: L'arrondi donne 0.0, conservé (0 = aucune surface chauffée, valide)
        """
        # GIVEN / WHEN
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=200.0,
            surface_chauffee=0.004,
        )

        # THEN
        assert batiment.surface_chauffee == 0.0

    def test_create_cross_validation_applies_on_rounded_values(self):
        """
        GIVEN: surface_chauffee et surface_plancher égales après arrondi
        WHEN: Validation du schéma
        THEN: Validation réussit (comparaison sur valeurs arrondies)
        """
        # GIVEN / WHEN
        batiment = BatimentCreate(
            **self.BASE_CREATE_PAYLOAD,
            surface_plancher=200.001,
            surface_chauffee=200.004,
        )

        # THEN
        assert batiment.surface_plancher == 200.0
        assert batiment.surface_chauffee == 200.0

    # ── BatimentUpdate ────────────────────────────────────────────────

    def test_update_surface_plancher_rounded_to_two_decimals(self):
        """
        GIVEN: Un payload BatimentUpdate avec surfacePlancher = 1200.567
        WHEN: Validation du schéma
        THEN: surface_plancher est arrondie à 1200.57
        """
        # GIVEN / WHEN
        update = BatimentUpdate.model_validate({"surfacePlancher": 1200.567})

        # THEN
        assert update.surface_plancher == 1200.57

    def test_update_surface_chauffee_rounded_to_two_decimals(self):
        """
        GIVEN: Un payload BatimentUpdate avec surfaceChauffee = 99.994
        WHEN: Validation du schéma
        THEN: surface_chauffee est arrondie à 99.99
        """
        # GIVEN / WHEN
        update = BatimentUpdate.model_validate({"surfaceChauffee": 99.994})

        # THEN
        assert update.surface_chauffee == 99.99

    def test_update_tiny_surface_plancher_rounds_to_none(self):
        """
        GIVEN: Un payload BatimentUpdate avec surfacePlancher = 0.003
        WHEN: Validation du schéma
        THEN: L'arrondi donne 0.00 → normalisé à None (0 = non renseignée)
        """
        # GIVEN / WHEN
        update = BatimentUpdate.model_validate({"surfacePlancher": 0.003})

        # THEN
        assert update.surface_plancher is None


class TestBatimentRaisonSociale:
    """Champs raison sociale exposés par BatimentResponse (IS-1963).

    Le calcul lui-même (sous-requête sur organisme_public) est couvert par
    ``tests/unit/models/test_batiment_model.py`` et par les tests d'intégration.
    """

    def test_response_exposes_null_raison_sociale(self):
        """
        GIVEN: Un batiment non chargé depuis la base (aucun SIREN résolu)
        WHEN: Conversion en BatimentResponse
        THEN: Les deux champs sont exposés à null (alias camelCase)
        """
        batiment = BatimentFactory.build(
            id=uuid.uuid4(),
            site_id=uuid.uuid4(),
            siren_proprietaire=None,
            siren_occupant=None,
        )

        response = BatimentResponse.model_validate(batiment).model_dump(
            mode="json", by_alias=True
        )

        assert response["raisonSocialeProprietaire"] is None
        assert response["raisonSocialeOccupant"] is None

    def test_response_exposes_the_resolved_raison_sociale(self):
        """
        GIVEN: Un batiment dont les raisons sociales sont résolues
        WHEN: Conversion en BatimentResponse
        THEN: Les valeurs sont exposées sous leur alias camelCase
        """
        batiment = BatimentFactory.build(
            id=uuid.uuid4(),
            site_id=uuid.uuid4(),
            siren_proprietaire="237500079",
            siren_occupant="219200466",
        )
        # Objet transient : l'affectation n'est jamais persistée.
        batiment.raison_sociale_proprietaire = "Ile-de-France"
        batiment.raison_sociale_occupant = "Malakoff"

        response = BatimentResponse.model_validate(batiment).model_dump(
            mode="json", by_alias=True
        )

        assert response["raisonSocialeProprietaire"] == "Ile-de-France"
        assert response["raisonSocialeOccupant"] == "Malakoff"
