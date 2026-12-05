"""Acceptance tests for the group-class layer.

These encode the reviewer's checklist:

1. what the original admission actually proves (and does *not*);
2. the 甲 / 乙 morning-and-afternoon arrangement;
3. the two perturbations (spare material removed; classroom promised elsewhere);
4. seen-content deduction, entitlement gating, no-leak on shortage;
5. the extra roster's real, serial-numbered claim.
"""

import os
import unittest

import hintdesk as H
from conftest import EXAMPLES
from hintdesk import scenario


def load(name):
    return H.Library.from_file(os.path.join(EXAMPLES, name))


class AdmissionAuditTests(unittest.TestCase):
    """The entry proves a fresh-ticket pair, not old-ticket continuation."""

    def test_fresh_sample_ticket_can_take_two_legal_pickups(self):
        lib = load("lantern.json")
        audit = H.audit_admission(lib)
        self.assertTrue(audit["fresh_two_useful"])
        self.assertTrue(audit["sample_ticket"]["legal_two_pickups"])
        self.assertEqual(audit["sample_ticket"]["stage"], 2)
        self.assertEqual(len(audit["sample_ticket"]["delivered"]), 2)

    def test_back_page_does_not_imply_old_ticket_continuation(self):
        # chain5: the witness is [Q1, Q2], but an old ticket that actually took
        # Q2 first cannot continue -- the back page's existence proves nothing
        # for that holder.
        lib = load("chain5.json")
        audit = H.audit_admission(lib)
        self.assertTrue(audit["fresh_two_useful"])
        dead = audit["old_ticket_dead_ends"]
        self.assertTrue(dead, "expected at least one dead-end first history")
        self.assertIn("Q2", {d["first_wording"] for d in dead})
        self.assertIn("does not prove", audit["proves"].lower())

    def test_lantern_old_tickets_all_continue(self):
        lib = load("lantern.json")
        audit = H.audit_admission(lib)
        self.assertFalse(audit["old_ticket_dead_ends"])
        for x in audit["old_ticket_inputs"]:
            self.assertTrue(x["continues"], x)

    def test_unservable_library_sample_ticket_is_not_legal(self):
        lib = load("twoways.json")
        audit = H.audit_admission(lib)
        self.assertFalse(audit["fresh_two_useful"])
        self.assertFalse(audit["sample_ticket"]["legal_two_pickups"])
        self.assertEqual(audit["sample_ticket"]["stage"], 0)


class GroupClassArrangementTests(unittest.TestCase):
    def setUp(self):
        self.lib = load("lantern.json")

    def test_morning_prep_lets_jia_claim_segment_two_in_the_afternoon(self):
        rep = scenario.run_group_class(self.lib)
        self.assertTrue(rep["opened"])
        # the teacher prepared 甲's continuation in the single morning slot
        self.assertEqual(len(rep["preps"]), 1)
        self.assertTrue(rep["preps"][0]["ok"])
        self.assertEqual(rep["preps"][0]["slot"], "S-morning")
        # 乙 actually claimed segment one in the same morning slot
        serials = rep["from_nos"]
        self.assertEqual(len(serials), 2)
        self.assertIn("C-0001", serials)
        self.assertIn("C-0002", serials)
        # 甲 ends at stage two; no delivery happened on the teacher's behalf
        self.assertEqual(rep["groups"]["甲"]["stage"], 2)
        self.assertTrue(rep["groups"]["甲"]["complete"])
        # 乙 ends at stage one and started noon practice on the success page
        self.assertEqual(rep["groups"]["乙"]["stage"], 1)
        self.assertTrue(rep["groups"]["乙"]["practice"])
        # closing is deferred for 乙 and not backfilled
        deferred = [e for e in rep["events"]
                    if e["event"] == "末次闭馆体验" and e["group"] == "乙"]
        self.assertEqual(deferred[0]["status"], "deferred")
        self.assertFalse(deferred[0]["backfilled"])

    def test_aids_are_held_by_yi_until_class_end(self):
        rep = scenario.run_group_class(self.lib)
        self.assertEqual(rep["aid_holder"], "乙")
        self.assertEqual(rep["aid_until"], "乙-班末")

    def test_waiting_record_shows_jia_waited_for_segment_two(self):
        rep = scenario.run_group_class(self.lib)
        wait = rep["waits"][0]
        self.assertEqual(wait["group"], "甲")
        self.assertEqual(wait["from"], "S-morning")
        self.assertEqual(wait["until"], "S-afternoon")


class PerturbationTests(unittest.TestCase):
    def setUp(self):
        self.lib = load("lantern.json")

    def test_missing_spare_material_breaks_segment_two(self):
        seg2 = H.content_of(self.lib, "p_north")
        rep = scenario.run_group_class(self.lib, withhold=[seg2])
        # the teacher's preparation is refused honestly -- not promised
        self.assertEqual(rep["preps"][0]["ok"], False)
        self.assertEqual(rep["preps"][0]["reason"], "no_material")
        # 甲 arrives but cannot claim segment two under the shortage
        self.assertEqual(rep["groups"]["甲"].get("claim_refused"), "no_material")
        self.assertEqual(rep["groups"]["甲"]["stage"], 1)
        self.assertFalse(rep["groups"]["甲"]["complete"])
        # only 乙's segment one was actually issued
        self.assertEqual(rep["from_nos"], ["C-0001"])
        # unclaimed pages are not revealed
        self.assertTrue(rep["no_unclaimed_leak"])

    def test_guarantee_mode_refuses_under_shortage(self):
        seg2 = H.content_of(self.lib, "p_north")
        rep = scenario.run_group_class(self.lib, withhold=[seg2],
                                       mode="guarantee")
        self.assertFalse(rep["opened"])
        self.assertEqual(rep["reason"], "no_completion_guarantee")
        self.assertFalse(rep["guarantee"]["甲"])
        self.assertFalse(rep["guarantee"]["乙"])

    def test_classroom_promised_elsewhere_blocks_opening(self):
        rep = scenario.run_group_class(self.lib, classroom_to_other=True)
        self.assertFalse(rep["opened"])
        self.assertEqual(rep["reason"], "classroom_taken")
        self.assertEqual(rep["classroom_owner"], "别组")
        self.assertEqual(rep["from_nos"], [])
        self.assertEqual(rep["groups"]["甲"]["stage"], 1)
        self.assertEqual(rep["groups"]["乙"]["stage"], 0)


class DeskRuleTests(unittest.TestCase):
    def setUp(self):
        self.lib = load("lantern.json")
        self.desk = H.TeachingDesk(self.lib)
        self.desk.open_slot("M", teacher_present=True)

    def _seg1_receipt(self):
        r = H.Receipt.build(ticket="t", library=self.lib.digest,
                            puzzle_id=self.lib.puzzle_id, transcript=())
        return self.desk.claim("t", r, scenario.SEG1, group="g", session="M",
                               slot="M", student_present=True)[0]

    def _seg2_receipt(self):
        r = self._seg1_receipt()
        self.desk.prepare("t", r, scenario.SEG2, group="g", slot="M")
        return self.desk.claim("t", r, scenario.SEG2, group="g", session="M",
                               slot="M", student_present=True)[0]

    def test_seen_content_is_deducted(self):
        r = self._seg2_receipt()
        # the lantern back page copies the room page's content; once seen, it
        # must not be handed over again
        with self.assertRaises(H.DeskError):
            self.desk.claim("t", r, scenario.FINAL, group="g", session="M",
                            slot="M", student_present=True)

    def test_entitlement_gates_back_pages(self):
        # a group still waiting (only segment one) cannot see the back page
        r1 = self._seg1_receipt()
        one = [m["text"] for m in self.desk.menu(r1, max_stage=1)]
        self.assertIn(scenario.SEG2, one)
        self.assertNotIn(scenario.FINAL, one)
        self.assertEqual(self.desk.menu(r1, max_stage=0), [])
        # once both segments are read, the back page is on the menu
        r2 = self._seg2_receipt()
        rows = [m["text"] for m in self.desk.menu(r2, max_stage=2)]
        self.assertIn(scenario.FINAL, rows)

    def test_teacher_cannot_prepare_without_being_present(self):
        r = self._seg1_receipt()
        self.desk.open_slot("A", teacher_present=False)
        c = self.desk.prepare("t", r, scenario.SEG2, group="g", slot="A")
        self.assertFalse(c.ok)
        self.assertEqual(c.reason, "teacher_absent")

    def test_teacher_cannot_claim_on_behalf(self):
        old = scenario.pick_prior(self.lib, "old", scenario.SEG1)
        with self.assertRaises(H.DeskError) as ctx:
            self.desk.claim("old", old, scenario.SEG2, group="g", session="M",
                            slot="M", student_present=False)
        self.assertEqual(ctx.exception.reason, "cannot_deliver_on_behalf")

    def test_old_ticket_needs_prepared_continuation(self):
        old = scenario.pick_prior(self.lib, "old", scenario.SEG1)
        with self.assertRaises(H.DeskError) as ctx:
            self.desk.claim("old", old, scenario.SEG2, group="g", session="M",
                            slot="M", student_present=True)
        self.assertEqual(ctx.exception.reason, "continuation_not_prepared")


class ExtraRosterAuditRunTests(unittest.TestCase):
    def test_another_roster_claims_and_records_from_no(self):
        lib = load("lantern.json")
        rep = scenario.run_extra_group(lib)
        self.assertEqual(rep["roster"]["group"], "丙")
        self.assertTrue(rep["prep"]["ok"])
        self.assertEqual(len(rep["emissions"]), 1)
        em = rep["emissions"][0]
        self.assertEqual(em["from_no"], "C-0001")
        self.assertTrue(em["content"])
        self.assertTrue(em["text"])
        self.assertEqual(em["stage"], 2)
        self.assertTrue(rep["completion"]["complete"])
        # the station ledger can retrieve the page it actually handed over
        self.assertEqual(len(rep["handed_over_ledger"]), 1)
        self.assertEqual(
            rep["handed_over_ledger"][0]["delivered"][0]["content"],
            em["content"])


if __name__ == "__main__":
    unittest.main()
