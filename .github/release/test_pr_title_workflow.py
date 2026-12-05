"""Dispatch contract for the metadata-only PR title check."""
import unittest
from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[1] / 'workflows/release-pr-title.yml'


class PrTitleWorkflowTests(unittest.TestCase):
    def test_title_check_runs_in_pull_request_context(self):
        workflow = WORKFLOW.read_text(encoding='utf-8')
        self.assertIn('\non:\n  pull_request:\n', workflow)
        self.assertNotIn('\n  pull_request_target:', workflow)

    def test_title_check_covers_new_and_edited_prs_on_release_branches(self):
        workflow = WORKFLOW.read_text(encoding='utf-8')
        self.assertIn('    branches: [dev, main]', workflow)
        self.assertIn('    types: [opened, edited, synchronize, reopened, ready_for_review]', workflow)
