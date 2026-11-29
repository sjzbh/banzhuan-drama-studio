"""P7 profile marker and first-run onboarding."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.onboarding import OnboardingService  # noqa: E402
from darkroom.profile import ProfileService  # noqa: E402


class ProfileOnboardingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-profile-")
        self.config = Config(Path(self.tmp.name) / "vault")

    def tearDown(self):
        self.tmp.cleanup()

    def test_profile_marker_is_physical_vault(self):
        default = ProfileService(self.config)
        self.assertEqual(default.current, "local")
        self.config.profile = "delivery"
        delivery = ProfileService(self.config)
        self.assertEqual(delivery.current, "delivery")
        self.assertTrue(Path(delivery.summary()["path"]).exists())
        self.assertEqual(delivery.summary()["vault"], str(self.config.vault_dir))

    def test_onboarding_completes_once(self):
        service = OnboardingService(self.config)
        self.assertTrue(service.summary()["needed"])
        self.assertFalse(service.complete()["needed"])
        self.assertTrue(service.summary()["completed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
