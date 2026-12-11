import base64
import copy
import json
import unittest

from services.client_field_crypto import (
    ClientFieldCryptoError,
    generate_encryption_key,
)

from services.client_field_key_config import (
    parse_client_field_key_config,
)

from services.client_import_metadata_crypto import (
    encrypt_import_metadata,
    decrypt_import_metadata,
)


class ImportMetadataCryptoTests(unittest.TestCase):

    def setUp(self):

        self.keys = {
            "metadata-test-v1": base64.urlsafe_b64encode(
                generate_encryption_key()
            ).decode("ascii"),
        }

        self.config = parse_client_field_key_config(
            json.dumps(self.keys),
            "metadata-test-v1",
        )

        self.context = {
            "spa_id": 101,
            "business_unit_id": 401,
            "import_run_id": 301,
            "config": self.config,
        }

        self.run_metadata = {
            "source_filename":
                "SYNTHETIC_PRIVATE_FILENAME.xlsx",

            "mapping_json": {
                "headers": [
                    "First Name",
                    "Informaci\u00f3n confidencial",
                ],
                "suggestions": [],
            },

            "options_json": {},
        }

        self.row_metadata = {
            "validation_errors": [
                "SYNTHETIC_PRIVATE_VALIDATION",
            ],

            "duplicate_details": {
                "matches": [{
                    "client_id": 202,
                    "name": "SYNTHETIC_PRIVATE_MATCH",
                }],
            },

            "error_message":
                "SYNTHETIC_PRIVATE_ERROR",
        }

    def encrypt(self, payload, **overrides):

        context = dict(self.context)
        context.update(overrides)

        return encrypt_import_metadata(
            payload,
            **context,
        )

    def recover(self, envelope, **overrides):

        context = {
            **self.context,
            "storage_state": 1,
        }

        context.update(overrides)

        return decrypt_import_metadata(
            envelope,
            **context,
        )

    def test_run_metadata_round_trip(self):

        state, envelope = self.encrypt(
            self.run_metadata
        )

        self.assertEqual(state, 1)

        self.assertEqual(
            self.recover(envelope),
            self.run_metadata,
        )

    def test_row_metadata_round_trip(self):

        state, envelope = self.encrypt(
            self.row_metadata,
            source_row_number=2,
        )

        self.assertEqual(state, 1)

        self.assertEqual(
            self.recover(
                envelope,
                source_row_number=2,
            ),
            self.row_metadata,
        )

    def test_empty_metadata_preserved(self):

        payload = {
            "validation_errors": [],
            "duplicate_details": {},
            "error_message": None,
        }

        _, envelope = self.encrypt(
            payload,
            source_row_number=2,
        )

        self.assertEqual(
            self.recover(
                envelope,
                source_row_number=2,
            ),
            payload,
        )

    def test_no_plaintext_and_randomized_encryption(self):

        _, first = self.encrypt(self.run_metadata)
        _, second = self.encrypt(self.run_metadata)

        self.assertNotEqual(first, second)

        self.assertNotIn(
            "SYNTHETIC_PRIVATE_FILENAME",
            json.dumps(first),
        )

        _, row = self.encrypt(
            self.row_metadata,
            source_row_number=2,
        )

        self.assertNotIn(
            "SYNTHETIC_PRIVATE",
            json.dumps(row),
        )

    def test_business_workspace_and_run_isolation(self):

        _, envelope = self.encrypt(
            self.run_metadata
        )

        for overrides in (
            {"spa_id": 102},
            {"business_unit_id": 402},
            {"import_run_id": 302},
        ):

            with self.subTest(overrides=overrides):

                with self.assertRaises(
                    ClientFieldCryptoError
                ):

                    self.recover(
                        envelope,
                        **overrides,
                    )

    def test_row_isolation(self):

        _, envelope = self.encrypt(
            self.row_metadata,
            source_row_number=2,
        )

        with self.assertRaises(
            ClientFieldCryptoError
        ):

            self.recover(
                envelope,
                source_row_number=3,
            )

    def test_metadata_domains_cannot_be_exchanged(self):

        _, run_envelope = self.encrypt(
            self.run_metadata
        )

        _, row_envelope = self.encrypt(
            self.row_metadata,
            source_row_number=2,
        )

        with self.assertRaises(
            ClientFieldCryptoError
        ):

            self.recover(
                run_envelope,
                source_row_number=2,
            )

        with self.assertRaises(
            ClientFieldCryptoError
        ):

            self.recover(row_envelope)

    def test_invalid_storage_state_rejected(self):

        _, envelope = self.encrypt(
            self.run_metadata
        )

        for state in (0, 2, True, None, "1"):

            with self.subTest(state=state):

                with self.assertRaises(
                    ClientFieldCryptoError
                ):

                    self.recover(
                        envelope,
                        storage_state=state,
                    )

    def test_plaintext_and_malformed_envelopes_rejected(self):

        for payload in (
            self.run_metadata,
            {},
            None,
            {"psp_encrypted_metadata": 123},
            {
                "psp_encrypted_metadata": "invalid",
                "unexpected": "value",
            },
        ):

            with self.assertRaises(
                ClientFieldCryptoError
            ):

                self.recover(payload)

    def test_tampering_rejected(self):

        _, envelope = self.encrypt(
            self.run_metadata
        )

        modified = dict(envelope)

        parts = modified[
            "psp_encrypted_metadata"
        ].split(".")

        first = parts[-1][0]

        parts[-1] = (
            ("B" if first == "A" else "A")
            + parts[-1][1:]
        )

        modified[
            "psp_encrypted_metadata"
        ] = ".".join(parts)

        with self.assertRaises(
            ClientFieldCryptoError
        ):

            self.recover(modified)

    def test_invalid_metadata_structure_rejected(self):

        for payload in (
            {},
            {"source_filename": "Synthetic"},
            {
                **self.run_metadata,
                "unexpected": "value",
            },
            {
                **self.run_metadata,
                "mapping_json": [],
            },
            {
                **self.run_metadata,
                "options_json": {
                    "invalid": float("nan"),
                },
            },
        ):

            with self.assertRaises(
                ClientFieldCryptoError
            ):

                self.encrypt(payload)

    def test_invalid_context_and_configuration_rejected(self):

        for overrides in (
            {"spa_id": 0},
            {"spa_id": True},
            {"business_unit_id": -1},
            {"import_run_id": "301"},
            {"source_row_number": 1},
            {"config": None},
        ):

            with self.assertRaises(
                ClientFieldCryptoError
            ):

                self.encrypt(
                    self.run_metadata,
                    **overrides,
                )

    def test_key_rotation_preserves_existing_metadata(self):

        original = copy.deepcopy(
            self.run_metadata
        )

        _, envelope = self.encrypt(original)

        rotated_keys = {
            **self.keys,
            "metadata-test-v2":
                base64.urlsafe_b64encode(
                    generate_encryption_key()
                ).decode("ascii"),
        }

        rotated = parse_client_field_key_config(
            json.dumps(rotated_keys),
            "metadata-test-v2",
        )

        self.assertEqual(
            self.recover(
                envelope,
                config=rotated,
            ),
            original,
        )

        _, new_envelope = self.encrypt(
            original,
            config=rotated,
        )

        self.assertEqual(
            self.recover(
                new_envelope,
                config=rotated,
            ),
            original,
        )

        with self.assertRaises(
            ClientFieldCryptoError
        ):

            self.recover(new_envelope)

        self.assertEqual(
            original,
            self.run_metadata,
        )


if __name__ == "__main__":
    unittest.main()
