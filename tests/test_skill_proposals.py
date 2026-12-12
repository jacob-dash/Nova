"""A program on this PC (a coding agent, a script) can hand Nova a skill that waits for the owner.

Before this the skills route had one voice, the owner's: whatever was posted went into use at once
and was labelled as written by the owner, so an agent's draft could only be made to wait by saving
it live and then setting it back, and a change to a skill in use could not be made to wait at all.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import Companion
from app.companion_api import make_router
from app.memory import Memory
from app.skills import Skills

BODY = "Steps:\n1. Do the thing.\n\nPitfalls:\n- None yet.\n\nCheck:\n- It worked."
NEW = "Steps:\n1. Do the thing better.\n\nPitfalls:\n- One.\n\nCheck:\n- It worked."


class SkillProposalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.memory = Memory(self.root / 'memory.db')
        app = FastAPI()
        app.include_router(make_router(self.memory, Companion(self.root), {}, self.root, Mock()))
        self.client = TestClient(app)
        self.skills = Skills(self.root)

    def tearDown(self):
        self.memory.db.close()
        self.temp.cleanup()

    def post(self, **fields):
        return self.client.post('/api/companion/skills', json=dict(dict(name='do-the-thing', when='Asked to do the thing'), **fields))

    def test_a_proposed_new_skill_waits_and_is_not_the_owners(self):
        answer = self.post(body=BODY, proposed=True, reason='from an audit')
        self.assertEqual(answer.status_code, 200)
        item = self.skills.get('do-the-thing')
        self.assertEqual(item['state'], 'proposed')
        self.assertEqual(item['origin'], 'agent')
        self.assertEqual(item['reason'], 'from an audit')
        self.assertEqual(self.skills.index(), '')   # not among the skills her prompt names

    def test_a_proposed_change_to_a_skill_in_use_changes_nothing_until_approved(self):
        self.post(body=BODY)
        answer = self.post(body=NEW, proposed=True, reason='clearer steps')
        self.assertEqual(answer.status_code, 200)
        item = self.skills.get('do-the-thing')
        self.assertEqual((item['state'], item['body'], item['version']), ('active', BODY, 1))
        self.assertEqual(item['pending']['body'], NEW)
        self.assertEqual(item['pending']['by'], 'agent')
        self.client.post('/api/companion/skills/do-the-thing/approve')
        item = self.skills.get('do-the-thing')
        self.assertEqual((item['body'], item['version'], item['pending']), (NEW, 2, None))

    def test_a_proposal_cannot_touch_a_locked_skill(self):
        self.post(body=BODY)
        self.client.put('/api/companion/skills/do-the-thing', json={'locked': True})
        self.assertEqual(self.post(body=NEW, proposed=True).status_code, 400)
        self.assertIsNone(self.skills.get('do-the-thing')['pending'])

    def test_the_owners_own_save_is_unchanged(self):
        self.post(body=BODY)
        item = self.skills.get('do-the-thing')
        self.assertEqual((item['state'], item['origin']), ('active', 'owner'))


if __name__ == '__main__':
    unittest.main()
