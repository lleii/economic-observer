from pathlib import Path
import unittest
import yaml


class DailyWorkflowTests(unittest.TestCase):
    def test_daily_schedule_and_isolation(self):
        workflow = yaml.safe_load(Path('.github/workflows/daily.yml').read_text(encoding='utf-8'))
        triggers = workflow.get('on', workflow.get(True))
        self.assertIn({'cron': '0 23 * * *'}, triggers['schedule'])
        self.assertEqual(len(triggers['schedule']), 3)
        collection = workflow['jobs']['collect']['steps']
        commands = '\n'.join(s.get('run', '') for s in collection)
        self.assertIn('publish_reading.py', commands)
        self.assertNotIn('crawl_policy_websites.py', commands)
        self.assertNotIn('collect_gov_gazettes.py', commands)
        self.assertEqual(workflow['jobs']['build']['needs'], 'collect')
        deploy = workflow['jobs']['deploy']
        self.assertEqual(deploy['needs'], 'build')
        self.assertTrue(any('verify_publication.py' in s.get('run', '') for s in deploy['steps']))
        for step in workflow['jobs']['build']['steps']:
            if 'build_semantic.py' in step.get('run', ''):
                self.assertTrue(step['continue-on-error'])
