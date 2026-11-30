import unittest

import support  # noqa: F401

from chemmaps.features import catalog_for, class_label, feature_by_key


class FeatureCatalogTest(unittest.TestCase):
    def test_dsstox_catalog_includes_logp(self):
        keys = [item["key"] for item in catalog_for("dsstox")]
        self.assertIn("LogP_pred", keys)
        found = feature_by_key("dsstox", "LogP_pred")
        self.assertEqual(found["label"], "LogP")
        self.assertEqual(found["type"], "range")

    def test_unknown_key_is_missing(self):
        self.assertIsNone(feature_by_key("dsstox", "not-a-feature"))

    def test_drugbank_class_label(self):
        self.assertEqual(class_label("drugbank"), "Drug group")
        self.assertEqual(class_label("dsstox"), "GHS category")
