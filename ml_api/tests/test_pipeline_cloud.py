"""Opt-in live provider smoke test for an explicitly selected initialized run."""
import os
import unittest

from pipeline import main


BACKEND = os.getenv("PETAL_TEST_CLOUD_BACKEND")
RUN_ID = os.getenv("PETAL_TEST_CLOUD_RUN")


@unittest.skipUnless(BACKEND in {"modal", "colab", "vastai"} and RUN_ID,
                     "Set PETAL_TEST_CLOUD_BACKEND and PETAL_TEST_CLOUD_RUN to opt in")
class CloudSmokeTest(unittest.TestCase):
    def test_train_remote(self):
        args = ["--backend", BACKEND, "--resume", RUN_ID, "--stage", "train"]
        if BACKEND == "vastai":
            if os.getenv("PETAL_TEST_ALLOW_PAID") != "yes":
                self.skipTest("Vast.ai needs explicit PETAL_TEST_ALLOW_PAID=yes")
            args.append("--allow-paid")
        root = os.getenv("PETAL_TEST_ARTIFACT_ROOT")
        if root:
            args += ["--artifact-root", root]
        self.assertEqual(main(args), 0)
