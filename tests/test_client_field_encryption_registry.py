"""Standalone tests for client field encryption policy."""

import importlib.util
import unittest
from pathlib import Path


source = (
    Path(__file__).resolve().parents[1]
    / "services"
    / "client_field_encryption_registry.py"
)

spec = importlib.util.spec_from_file_location(
    "client_field_encryption_registry",
    source,
)

registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)


class ClientFieldRegistryTests(unittest.TestCase):

    def test_exact_pilot_scope(self):
        self.assertEqual(
            registry.get_protected_client_fields(),
            frozenset({
                "client_health_profile.allergies",
                "client_health_profile.medications",
            }),
        )

    def test_allergies_registered(self):
        self.assertTrue(
            registry.is_protected_client_field(
                "client_health_profile.allergies"
            )
        )

    def test_medications_registered(self):
        self.assertTrue(
            registry.is_protected_client_field(
                "client_health_profile.medications"
            )
        )

    def test_other_fields_not_registered(self):
        for column in (
            "skin_concerns",
            "skin_conditions",
            "current_medical_conditions",
            "past_medical_treatments",
            "notes1",
            "notes2",
            "notes3",
            "recent_injections",
            "recent_laser",
            "skin_type_id",
        ):
            with self.subTest(column=column):
                self.assertFalse(
                    registry.is_protected_client_field(
                        f"client_health_profile.{column}"
                    )
                )

    def test_display_labels_not_identifiers(self):
        for label in (
            "Allergies",
            "Medications",
            "User Def 5",
            "User Def 6",
            "Alergias",
            "Medicamentos",
            "Custom Business Label",
        ):
            with self.subTest(label=label):
                self.assertFalse(
                    registry.is_protected_client_field(label)
                )

    def test_wrong_table_rejected(self):
        self.assertFalse(
            registry.is_protected_client_field(
                "clients.allergies"
            )
        )

    def test_unqualified_identifier_rejected(self):
        self.assertFalse(
            registry.is_protected_client_field("allergies")
        )

    def test_exact_identifier_required(self):
        for field_id in (
            "CLIENT_HEALTH_PROFILE.ALLERGIES",
            " client_health_profile.allergies",
            "client_health_profile.allergies ",
        ):
            with self.subTest(field_id=field_id):
                self.assertFalse(
                    registry.is_protected_client_field(field_id)
                )

    def test_invalid_types_rejected(self):
        for value in (None, 123, True, [], {}):
            self.assertFalse(
                registry.is_protected_client_field(value)
            )

    def test_registry_immutable(self):
        fields = registry.get_protected_client_fields()

        self.assertIsInstance(fields, frozenset)

        with self.assertRaises(AttributeError):
            fields.add("client_health_profile.notes1")

    def test_require_registered_field(self):
        field_id = "client_health_profile.allergies"

        self.assertEqual(
            registry.require_protected_client_field(field_id),
            field_id,
        )

    def test_require_unregistered_field_rejected(self):
        with self.assertRaises(
            registry.ClientFieldRegistryError
        ):
            registry.require_protected_client_field(
                "client_health_profile.notes1"
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
