"""分支對話的摘要邊界與訊息 ID 重映射測試。

執行：.venv/Scripts/python tests/branch_boundary_test.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = os.environ.get("WOOF_DATA") or tempfile.mkdtemp(prefix="woof_branch_test_")
os.environ["WOOF_DATA"] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from woof import store


class BranchBoundary(unittest.TestCase):
    def setUp(self):
        self.sid = store.create_session(None, None)["id"]
        self.early = store.add_message(self.sid, "user", [{"type": "text", "text": "較早的要求"}])["id"]
        self.boundary = store.add_message(self.sid, "assistant", [{"type": "text", "text": "後面才出現的資訊"}])["id"]
        self.last = store.add_message(self.sid, "user", [{"type": "text", "text": "最後一則"}])["id"]
        self.state = {"summary": {"through": self.boundary, "text": "包含後面才出現的資訊",
                                  "kept": [self.early, self.last]},
                      "prune": {"through": self.boundary}}
        store.update_session(self.sid, engine_state=self.state)

    def test_old_branch_gets_only_raw_history_it_contains(self):
        branch = store.fork_session(self.sid, self.early, "較早的分支")
        self.assertNotIn("summary", branch["engine_state"])
        self.assertNotIn("prune", branch["engine_state"])
        self.assertEqual([m["content"][0]["text"] for m in store.get_messages(branch["id"])], ["較早的要求"])
        self.assertEqual(store.get_session(self.sid)["engine_state"], self.state)

    def test_summary_at_cut_is_kept_and_ids_are_remapped(self):
        branch = store.fork_session(self.sid, self.boundary, "切在摘要邊界")
        state = branch["engine_state"]
        messages = store.get_messages(branch["id"])
        self.assertEqual(state["summary"]["through"], messages[-1]["id"])
        self.assertEqual(state["summary"]["kept"], [messages[0]["id"]])
        self.assertEqual(state["prune"]["through"], messages[-1]["id"])

    def test_full_branch_keeps_valid_summary(self):
        self.state["summary"].update(inflight=self.early, inflight_text="原對話進行中的要求")
        store.update_session(self.sid, engine_state=self.state)
        branch = store.fork_session(self.sid, 0, "完整分支")
        self.assertNotIn("inflight_text", branch["engine_state"]["summary"])
        messages = store.get_messages(branch["id"])
        self.assertEqual(len(messages), 3)
        self.assertEqual(branch["engine_state"]["summary"]["through"], messages[1]["id"])

    def test_provisional_summary_is_not_carried_to_new_branch(self):
        self.state["summary"]["fallback"] = True
        self.state["summary"]["redo"] = {"base": {"through": self.early}, "n": 0}
        store.update_session(self.sid, engine_state=self.state)
        branch = store.fork_session(self.sid, 0, "新分支")
        self.assertNotIn("summary", branch["engine_state"])
        self.assertEqual(len(store.get_messages(branch["id"])), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
