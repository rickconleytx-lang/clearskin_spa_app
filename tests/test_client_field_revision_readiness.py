import unittest

from services.client_field_readiness import _READINESS_SQL


class RevisionReadinessTests(unittest.TestCase):

    def test_required_revision_safeguards_present(self):

        for requirement in (
            "client_import_revision",
            "pg_catalog.int8",
            "a.attnotnull",
            "chk_client_import_revision_positive",
            "c.convalidated",
            "c.conenforced",
            "trg_psp_client_import_revision",
            "psp_advance_client_import_revision()",
            "t.tgtype = 19",
            "trg_psp_client_import_storage",
        ):

            with self.subTest(requirement=requirement):

                self.assertIn(
                    requirement,
                    _READINESS_SQL,
                )
