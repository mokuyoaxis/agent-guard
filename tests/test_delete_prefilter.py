"""Boolean screening semantics for repeated command heads. No shell execution."""

import unittest

from core import classifier


class DeletePrefilterTests(unittest.TestCase):
    def test_repeated_heads_with_and_without_action(self):
        for head, actions in (("git", ("clean", "reset", "restore", "checkout", "push")),
                              ("find", ("-delete",))):
            prefix = (head + " ") * 1024
            self.assertFalse(classifier.matches_destructive_prefilter(prefix + "status"))
            self.assertFalse(classifier._matches_destructive_smell(prefix + "status"))
            for action in actions:
                with self.subTest(action=action):
                    command = prefix + ". " + action
                    self.assertTrue(classifier.matches_destructive_prefilter(command))
                    self.assertTrue(classifier._matches_destructive_smell(command))
                    self.assertFalse(classifier.matches_destructive_prefilter(command + "x"))
                    self.assertTrue(classifier.matches_destructive_prefilter(command + " " + prefix))

    def test_segment_boundaries_and_continuation(self):
        for head, tail in (("git git", "push"), ("find x find .", "-delete")):
            for sep in (";", "|", "&", "\n", "\r\n"):
                with self.subTest(head=head, sep=sep):
                    self.assertFalse(classifier.matches_destructive_prefilter(head + sep + tail))
            self.assertTrue(classifier.matches_destructive_prefilter(head + " \\\n" + tail))
        for command in ("git -C git re\\\nset", "git git 'pu'sh", "find find -de'le'te"):
            self.assertTrue(classifier.matches_destructive_prefilter(command), command)

    def test_restart_uses_the_original_word_boundaries(self):
        for command in ("git xgit push", "git git_ clean", "find xfind -delete",
                        "find find_ -delete", "git égit checkout"):
            self.assertIsNotNone(classifier.DESTRUCTIVE_PREFILTER_RE.search(command), command)
        for command in ("xgit push", "find_ -delete", "git git pushx", "find -deleteX"):
            self.assertFalse(classifier.matches_destructive_prefilter(command), command)
        command = "GIT git PUSH"
        self.assertIsNone(classifier.DESTRUCTIVE_PREFILTER_RE.search(command))
        self.assertIsNotNone(classifier.DESTRUCTIVE_PREFILTER_RE_WINDOWS.search(command))

    def test_opaque_find_consumes_one_operand_character(self):
        smell = classifier.DESTRUCTIVE_SMELL_RE.search
        self.assertIsNone(smell("find -delete"))
        for command in ("find x find -delete", "find x find \\\n-delete", "find x;find -DELETE",
                        "xfind . find . -deleteX", "find x find\t\\\n . -delete"):
            self.assertIsNotNone(smell(command), command)
        self.assertIsNotNone(smell("xgit xgit push"))
        self.assertIsNone(smell("git xgit;push"))
