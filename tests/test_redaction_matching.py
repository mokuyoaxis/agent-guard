"""Regression cases for store-path offsets and secret context extraction."""

import json
import unittest
from pathlib import Path

from core import redaction

FIXTURES = json.loads((Path(__file__).parent / "fixtures/secrets/store-references.json").read_bytes())


class StoreReferenceTests(unittest.TestCase):
    def test_first_match_preserves_boundaries_and_priority(self):
        for text, expected in FIXTURES["matches"]:
            with self.subTest(text=text):
                start = text.index(expected)
                hit = redaction._secret_source_reference(text)
                self.assertEqual(hit, (expected, start, start + len(expected), "secret store reference"))

    def test_markers_do_not_change_property_and_template_exclusions(self):
        for text in FIXTURES["excluded"]:
            with self.subTest(text=text):
                self.assertIsNone(redaction._secret_source_reference(text, bash=True))

    def test_all_store_names_and_suffixes_remain_detectable(self):
        for marker in sorted(redaction.SECRET_STORE_NAMES) + list(redaction.SECRET_STORE_SUFFIXES):
            path = "src/" + ("file" if marker in redaction.SECRET_STORE_SUFFIXES else "") + marker
            with self.subTest(path=path):
                text = "cat " + path
                for bash in (False, True):
                    hit = redaction._secret_source_reference(text, bash=bash)
                    # The shell-aware dotenv scanner reports the basename
                    # and the entire argument span; text uses basename offsets.
                    raw = marker if marker == FIXTURES["dotenv"] else path
                    start = 8 if marker == FIXTURES["dotenv"] and not bash else 4
                    self.assertEqual(hit, (raw, start, len(text), "secret store reference"))

    def test_long_inputs_with_and_without_later_reference(self):
        for unit in ("{", "a@", "a/"):
            prefix = unit * (4096 // len(unit))
            self.assertIsNone(redaction._secret_source_reference(prefix, bash=True))
        text = "{" * 4096 + " " + FIXTURES["long_tail"]
        self.assertEqual(redaction._secret_source_reference(text)[:3], (FIXTURES["long_tail"], 4097, len(text)))


class SecretContextTests(unittest.TestCase):
    def test_context_preserves_first_eligible_key_on_current_line(self):
        for prefix, context in (("123--a-key9 = '  ", "key=a-key9"), ("foo.bar: \"", "key=bar"),
                                ("中ApiKey\t=\t", "key=ApiKey"), ("0-_a1: ", "key=_a1"),
                                ("foo=\n ", "prose"), ("a = ''", "prose"), ("123- = ", "prose"),
                                ("A" * 4096 + "!", "prose"), ("key:" + " " * 4096 + "!", "prose")):
            with self.subTest(context=context):
                self.assertEqual(redaction._note_context(prefix + "value", len(prefix)), context)

    def test_variable_acronyms_and_metadata(self):
        for name in ("HTTPApiKey", "APIToken", "XMLAuthValue", "ABCPassword", "A" * 4096 + "Token"):
            self.assertTrue(redaction._secret_bearing_name(name), name)
        for name in ("A" * 4096, "Author", "HTTPTokenCount", "ApiKeyEnabled", "MONKEY", "Key"):
            self.assertFalse(redaction._secret_bearing_name(name), name)
        self.assertTrue(redaction._secret_bearing_name("Key", explicit_environment=True))
