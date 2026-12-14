import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_docs_links as mod


class TestCheckDocsLinks(unittest.TestCase):
    def test_valid_relative_and_anchor_links_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "GUIDE.md").write_text("# Setup Guide\n", encoding="utf-8")
            readme = root / "README.md"
            readme.write_text(
                '# Hello World\n\n<a id="custom-anchor"></a>\n'
                'See [Hello](#hello-world), [Custom](#custom-anchor), and [Guide](GUIDE.md#setup-guide).\n',
                encoding="utf-8",
            )
            self.assertEqual(mod.slugify_github_heading("TypeScript / JavaScript"), "typescript--javascript")
            self.assertEqual(mod.check_file(readme, root, check_http=False), [])

    def test_missing_relative_link_and_anchor_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readme = root / "README.md"
            readme.write_text(
                "# Title\n\n[Missing](DOES_NOT_EXIST.md) and [Bad](#nope)\n",
                encoding="utf-8",
            )
            errs = mod.check_file(readme, root, check_http=False)
            self.assertEqual(len(errs), 2)

    def test_banned_discord_and_repo_discussions_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = root / "CONTRIBUTING.md"
            doc.write_text(
                "[Discord](https://discord.gg/futureagi)\n"
                "[Discussions](https://github.com/future-agi/omega/discussions)\n"
                "[Org Discussions](https://github.com/orgs/future-agi/discussions)\n",
                encoding="utf-8",
            )
            errs = mod.check_file(doc, root, check_http=False)
            self.assertEqual(len(errs), 2)
            self.assertTrue(any("Discord" in e for e in errs))
            self.assertTrue(any("discussions" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
