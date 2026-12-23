"""Unit tests for the IPPER database naming convention hook."""

import ast
import textwrap

from scripts.hooks.check_db_naming import DBNamingChecker


def _check(source: str) -> list[str]:
    """Run the checker on a Python source snippet and return the messages."""
    checker = DBNamingChecker("app/models/sample.py")
    checker.visit(ast.parse(textwrap.dedent(source)))
    return [message for _lineno, message in checker.errors]


class TestModelDetection:
    def test_direct_base_subclass_is_checked(self):
        """
        GIVEN a model inheriting directly from Base with an unprefixed Boolean
        WHEN the checker visits the file
        THEN the Boolean naming violation is reported
        """
        errors = _check(
            '''
            class Site(Base):
                __tablename__ = "site"
                verifie = Column(Boolean(), default=False)
            '''
        )

        assert any("Colonne Boolean 'verifie'" in error for error in errors)

    def test_indirect_subclass_is_checked_through_inheritance_chain(self):
        """
        GIVEN a model hierarchy PDL(Base) -> PDLNetwork(PDL) -> PDLElectricite(PDLNetwork)
        WHEN the leaf class declares an unprefixed Boolean column
        THEN the violation is reported even though the leaf does not inherit from Base
        """
        errors = _check(
            '''
            class PDL(Base):
                __tablename__ = "pdl"

            class PDLNetwork(PDL):
                pass

            class PDLElectricite(PDLNetwork):
                __tablename__ = "pdl_electricite"
                flag = Column(Boolean, nullable=False, default=False)
            '''
        )

        assert any("Colonne Boolean 'flag'" in error for error in errors)

    def test_class_with_tablename_but_unknown_base_is_checked(self):
        """
        GIVEN a class declaring __tablename__ whose base is not visible in the file
        WHEN the checker visits the file
        THEN it is treated as a model and its columns are checked
        """
        errors = _check(
            '''
            class Mixed(SomeMixin):
                __tablename__ = "mixed"
                debut = Column(Date, nullable=True)
            '''
        )

        assert any("Colonne Date 'debut'" in error for error in errors)

    def test_plain_class_is_ignored(self):
        """
        GIVEN a class that is neither a Base subclass nor declares __tablename__
        WHEN the checker visits the file
        THEN its attributes are not checked
        """
        errors = _check(
            '''
            class Helper:
                verifie = Column(Boolean())
            '''
        )

        assert errors == []


class TestForeignKeys:
    def test_joined_inheritance_primary_key_named_id_is_accepted(self):
        """
        GIVEN a subclass whose primary key is also a ForeignKey to the parent table
        WHEN the checker visits the model
        THEN the FK suffix rule does not apply to the inherited primary key
        """
        errors = _check(
            '''
            class PDL(Base):
                __tablename__ = "pdl"

            class PDLOffNetwork(PDL):
                __tablename__ = "pdl_gaz_hors_reseau"
                id = Column(ForeignKey("pdl.id", ondelete="CASCADE"), primary_key=True)
            '''
        )

        assert errors == []

    def test_plain_foreign_key_without_id_suffix_is_rejected(self):
        """
        GIVEN a non-primary ForeignKey column not ending with _id
        WHEN the checker visits the model
        THEN the FK suffix violation is reported
        """
        errors = _check(
            '''
            class Batiment(Base):
                __tablename__ = "batiment"
                site = Column(ForeignKey("site.id"), nullable=False)
            '''
        )

        assert any("Foreign Key 'site'" in error for error in errors)


class TestBooleanColumns:
    def test_prefixed_boolean_passes(self):
        """
        GIVEN Boolean columns prefixed with is_/est_/has_/a_
        WHEN the checker visits the model
        THEN no violation is reported
        """
        errors = _check(
            '''
            class Site(Base):
                __tablename__ = "site"
                est_verifie = Column(Boolean(), default=False)
                is_active = Column(Boolean, default=True)
                has_mandat = Column(Boolean)
                a_emprise = Column(Boolean)
            '''
        )

        assert errors == []

    def test_bare_boolean_type_name_is_detected(self):
        """
        GIVEN a Boolean column declared with the bare type (Boolean, not Boolean())
        WHEN the checker visits the model
        THEN the prefix rule still applies
        """
        errors = _check(
            '''
            class Pdl(Base):
                __tablename__ = "pdl"
                flag = Column(Boolean, nullable=False)
            '''
        )

        assert any("Colonne Boolean 'flag'" in error for error in errors)
