"""Provider, PCM snapshot, fallback and receipt contracts; no real network."""
from tests import isolation  # noqa: F401
import asyncio
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import soundfile as sf

from sonalore_app import inference_providers as providers
from sonalore_app import remote_operations as operations
from sonalore_app.durable import atomic_json
from sonalore_app.model_runtime import ModelManager


REMOTE_DEFAULTS = {**providers.DEFAULTS, 'base_url': 'http://127.0.0.1:19876'}


class ProvenNotAccepted(RuntimeError):
    proven_not_accepted = True


class ReceiptContractTests(unittest.TestCase):
    def test_missing_receipt_means_no_existing_operation(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(operations.receipt(Path(tmp) / "missing.json"), {})
            self.assertEqual(operations.receipt(None), {})

    def test_receipt_wrong_json_shapes_require_repair(self):
        values = [[], None, "completed", 42, True, {"state": []}, {"state": None}, {"state": 42}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            for value in values:
                with self.subTest(value=value):
                    path.write_text(json.dumps(value), encoding="utf-8")
                    self.assertEqual(operations.receipt(path), {
                        "state": "receipt_corrupt", "recovery_required": True,
                    })
                    with self.assertRaises(operations.ResultNeedsRepair):
                        with operations.accepted_result_guard(path):
                            raise ValueError("invalid result")
                    with self.assertRaises(ValueError):
                        operations.mark_local_fallback(path)

    def test_broken_json_and_unreadable_receipt_require_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            path.write_text("{", encoding="utf-8")
            self.assertEqual(operations.receipt(path)["state"], "receipt_corrupt")
            self.assertTrue(operations.receipt(Path(tmp))["recovery_required"])

    def test_valid_receipt_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            value = {"state": "downloaded", "job_id": "unit-test", "metrics": {"seconds": 1}}
            atomic_json(path, value)
            self.assertEqual(operations.receipt(path), value)
            atomic_json(path, {})
            self.assertEqual(operations.receipt(path), {})

    def test_accepted_result_errors_cannot_enable_recomputation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            for state in ("submitted", "completed", "downloaded", "receipt_corrupt"):
                with self.subTest(state=state):
                    atomic_json(path, {"state": state})
                    with self.assertRaises(operations.ResultNeedsRepair) as caught:
                        with operations.accepted_result_guard(path):
                            raise ValueError("bad output")
                    self.assertTrue(caught.exception.fallback_unsafe)
                    self.assertIsInstance(caught.exception.__cause__, ValueError)

    def test_only_proven_nonacceptance_can_mark_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            atomic_json(path, {"state": "proven_not_accepted", "key": "same-operation"})
            operations.mark_local_fallback(path)
            self.assertEqual(operations.receipt(path), {"state": "local_fallback", "key": "same-operation"})
            operations.mark_local_fallback(path)
            atomic_json(path, {"state": "completed"})
            with self.assertRaises(ValueError):
                operations.mark_local_fallback(path)

    def test_cancellation_intent_survives_until_confirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            self.assertFalse(operations.cancel_pending(path))
            operations.cancel(path)
            self.assertTrue(operations.cancel_pending(path))
            atomic_json(path, {"state": "canceled", "cancel_resolved": True})
            self.assertFalse(operations.cancel_pending(path))

    def test_snapshots_are_deep_copied_and_secrets_are_not_persisted(self):
        original = {"nested": [{"api_key": "secret", "Authorization": "secret", "value": [1]}]}
        saved = operations.without_secrets(original)
        self.assertEqual(saved, {"nested": [{"value": [1]}]})
        saved["nested"][0]["value"].append(2)
        self.assertEqual(original["nested"][0]["value"], [1])
        self.assertEqual(operations.saved_config()["asr_provider"], "local")
        self.assertEqual(operations.saved_config(remote_reference=True)["asr_provider"], "local")
