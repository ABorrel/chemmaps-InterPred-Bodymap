import unittest

import support


class FormTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        support.ensure_django()
        from chemmaps.forms import descDSSToxMapChoice
        from interferences.forms import QSARModelChoice
        from toolchem.forms import updateForm

        cls.dsstox = descDSSToxMapChoice
        cls.model = QSARModelChoice
        cls.update = updateForm

    def test_dsstox_accepts_logp(self):
        form = self.dsstox(data={"desc": ["LogP_pred"], "chem": "CCCCO"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.clean_desc(), ["LogP_pred"])

    def test_dsstox_rejects_an_unknown_descriptor(self):
        form = self.dsstox(data={"desc": ["not-a-choice"], "chem": "CCCCO"})
        self.assertFalse(form.is_valid())

    def test_other_forms_construct(self):
        self.assertIsNotNone(self.model())
        self.assertIsNotNone(self.update())
