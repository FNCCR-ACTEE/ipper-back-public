"""Mapping contract of the derived raison sociale fields (IS-1963)."""

from sqlalchemy import insert, select

from app.models.batiment import Batiment


RAISON_SOCIALE_FIELDS = {
    "raison_sociale_proprietaire": "batiment.siren_proprietaire",
    "raison_sociale_occupant": "batiment.siren_occupant",
}


class TestBatimentRaisonSocialeMapping:
    """Raison sociale = ``organisme_public.nom`` du SIREN, lue dans le SELECT."""

    def test_raison_sociale_is_a_scalar_subquery_on_the_op_name(self):
        """
        GIVEN: Le mapping de Batiment
        WHEN: Compilation du SELECT de l'entité
        THEN: Le nom de l'OP est lu par sous-requête corrélée, sans jointure
        """
        sql = str(select(Batiment))

        for field, local_column in RAISON_SOCIALE_FIELDS.items():
            expression = str(Batiment.__mapper__.column_attrs[field].expression)

            # Une sous-requête (pas une simple colonne), corrélée sur le SIREN
            # du batiment et ne ramenant que le nom de l'organisme.
            assert "SELECT organisme_public.nom" in expression
            assert local_column in expression

        assert "JOIN organisme_public" not in sql

    def test_raison_sociale_never_fetches_the_op_geometry(self):
        """
        GIVEN: Le mapping de Batiment
        WHEN: Compilation du SELECT de l'entité
        THEN: La géométrie de l'organisme public n'est jamais rapatriée

        La géométrie d'un OP (emprise d'une commune, d'un département…) peut
        peser plusieurs Mo : la récupérer une ou deux fois par bâtiment ruinerait
        les listes de plusieurs centaines de lignes, objet de ce ticket.
        """
        sql = str(select(Batiment))

        assert "ST_AsEWKB(organisme_public" not in sql

    def test_raison_sociale_is_read_only_and_not_a_column(self):
        """
        GIVEN: Le mapping de Batiment
        WHEN: Inspection de la table et des INSERT
        THEN: Les champs ne sont pas des colonnes (aucune migration, non writable)
        """
        columns = Batiment.__table__.columns.keys()
        insert_sql = str(insert(Batiment))

        for field in RAISON_SOCIALE_FIELDS:
            assert field not in columns
            assert field not in insert_sql
