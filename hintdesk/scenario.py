"""Concrete group-class scenarios for the lantern demo library.

Two arrangements are exercised:

* ``run_group_class`` -- the 甲 / 乙 morning-and-afternoon arrangement, including
  the two required perturbations (withdraw the spare material; restore it but
  give the classroom to another group);
* ``run_extra_group`` -- a second roster with a ticket that has *actually*
  already picked one page, claimed at the desk and recorded under a ``from_no``.

Everything is deterministic and offline.  The report is plain JSON-able data so
it can be audited after the class.
"""

from __future__ import annotations

from .content import Library
from .desk import InnerOffice
from .groupclass import DeskError, TeachingDesk
from .receipts import Receipt
from .station import OfficeRouteAdapter, Station


# lantern demo wordings (segments are pickups, the last is the back page)
SEG1 = "现场可能是谁？"
SEG2 = "灯在哪间屋亮过？"
FINAL = "最后核对灯的位置。"


def _empty(lib: Library, ticket: str) -> Receipt:
    return Receipt.build(ticket=ticket, library=lib.digest,
                         puzzle_id=lib.puzzle_id, transcript=())


def pick_prior(lib: Library, ticket: str, wording: str, *,
               material=()) -> Receipt:
    """Represent a page the holder *actually* picked before today.

    Uses a throwaway station over a copy of the material ledger so the historical
    pickup is a real, delivered step (not a claimed one).
    """
    station = Station(OfficeRouteAdapter(InnerOffice(lib, withheld=material)))
    receipt, step, _ = station.ask(_empty(lib, ticket), wording)
    if step is None:
        raise DeskError("prior_pickup_failed", f"{wording!r} delivered nothing")
    return receipt


def _no_leak(desk: TeachingDesk, receipts: list[Receipt]) -> bool:
    """True iff withheld content never appears in any offered set (no leak)."""
    withheld = set(desk.office.material())
    if not withheld:
        return True
    for r in receipts:
        for row in desk.office.menu(r):
            if withheld & set(row["offered"]):
                return False
    return True


def _event(name: str, group: str, status: str, basis: str, *,
           deferred_to: str | None = None,
           backfilled: bool = False) -> dict:
    return {"event": name, "group": group, "status": status, "basis": basis,
            "deferred_to": deferred_to, "backfilled": backfilled}


def run_group_class(lib: Library, *, withhold=(), classroom_to_other: bool = False,
                    mode: str = "on_arrival",
                    seg1: str = SEG1, seg2: str = SEG2,
                    final: str = FINAL) -> dict:
    """Run the 甲 / 乙 arrangement and report what each group actually got.

    ``mode`` is ``"on_arrival"`` (open the stages that are actually feasible as
    students turn up) or ``"guarantee"`` (only open if a completion-guaranteed
    full path exists for every group now).
    """
    if mode not in ("on_arrival", "guarantee"):
        raise ValueError(f"unknown mode {mode!r}")

    report: dict = {
        "mode": mode,
        "material_withheld": sorted(set(withhold)),
        "classroom": "领页教室-A",
        "classroom_owner": "甲组/乙组",
        "registrations_before_open": True,
        "opened": False,
        "reason": "",
        "detail": "",
        "preps": [],
        "emissions": [],
        "arrivals": [],
        "waits": [],
        "events": [],
        "groups": {},
        "no_unclaimed_leak": False,
        "guarantee": {},
        "from_nos": [],
    }

    # 甲 already holds a real first page from before today.
    jia_old = pick_prior(lib, "jia-ticket", seg1)
    report["groups"]["甲"] = {"ticket": "jia-ticket", "roster": ["jia-ticket"],
                              "entry_stage": jia_old.stage}

    # The classroom is a single resource; if it is promised elsewhere, the
    # original plan cannot open at all -- even with full material.
    if classroom_to_other:
        report["classroom_owner"] = "别组"
        report["reason"] = "classroom_taken"
        report["detail"] = ("the page-pickup classroom is already promised to "
                            "another group; the original plan cannot open class")
        report["groups"]["乙"] = {"ticket": "yi-ticket", "roster": ["yi-ticket"],
                                  "entry_stage": 0}
        report["groups"]["甲"]["stage"] = jia_old.stage
        report["groups"]["乙"]["stage"] = 0
        return report

    desk = TeachingDesk(lib, material=withhold)
    report["opened"] = True
    desk.open_slot("S-morning", teacher_present=True)
    yi_receipt = _empty(lib, "yi-ticket")
    report["groups"]["乙"] = {"ticket": "yi-ticket", "roster": ["yi-ticket"],
                              "entry_stage": 0}

    # 甲 confirmed its reservation first among the two groups; 甲 is not present
    # in the morning (arrives only when segment two opens), so only *preparation*
    # happens in the single pre-noon slot.
    report["arrivals"].append({"group": "甲", "slot": "S-afternoon",
                               "student_present": True})
    report["arrivals"].append({"group": "乙", "slot": "S-morning",
                               "student_present": True})
    report["waits"].append({"group": "甲", "from": "S-morning",
                            "until": "S-afternoon",
                            "record": "waiting for segment two to open"})

    # guarantee feasibility (whole-course completion promised up front)
    if mode == "guarantee":
        jia_plan = desk.completion_plan(jia_old, pickups=[seg2],
                                        finals=[final], require_final=False)
        yi_plan = desk.completion_plan(yi_receipt, pickups=[seg1, seg2],
                                       finals=[final], require_final=False)
        report["guarantee"] = {"甲": jia_plan["ok"], "乙": yi_plan["ok"],
                               "jia_reason": jia_plan["reason"],
                               "yi_reason": yi_plan["reason"]}
        if not (jia_plan["ok"] and yi_plan["ok"]):
            report["opened"] = False
            report["reason"] = "no_completion_guarantee"
            report["detail"] = ("a completion-guaranteed whole course cannot be "
                                "promised under the current material/constraints")
            return report

    # teacher prepares 甲's continuation in the only pre-noon slot
    prep = desk.prepare("jia-ticket", jia_old, seg2, group="甲",
                        slot="S-morning")
    report["preps"].append(prep.summary())

    # 乙 may use the same morning slot to actually claim segment one
    try:
        yi_receipt, em = desk.claim("yi-ticket", yi_receipt, seg1, group="乙",
                                    session="S-morning", slot="S-morning",
                                    student_present=True)
        report["emissions"].append(em.summary())
        # the used aid set is occupied by 乙 until its class ends
        desk.occupy_aids("乙", {em.content}, until="乙-班末")
        report["aid_holder"] = desk.aids_holder
        report["aid_until"] = desk.aids_until
        # success page of the earlier stage entitles noon practice
        report["events"].append(_event("午间练习", "乙", "granted",
                                       basis="先阶段成功页"))
    except DeskError as exc:
        report["events"].append(_event("午间练习", "乙", "denied", basis=exc.reason))

    # afternoon: teacher is gone; an old ticket may still claim a *prepared*
    # continuation, but no new slot can be adjusted.
    desk.close_slot("S-morning")
    desk.open_slot("S-afternoon", teacher_present=False)

    jia_receipt = jia_old
    if prep.ok:
        try:
            jia_receipt, em = desk.claim("jia-ticket", jia_receipt, seg2,
                                         group="甲", session="S-afternoon",
                                         slot="S-afternoon",
                                         student_present=True)
            report["emissions"].append(em.summary())
        except DeskError as exc:
            report["groups"]["甲"]["claim_refused"] = exc.reason
    else:
        report["groups"]["甲"]["claim_refused"] = prep.reason

    # closing experience: needs both segments read (stage >= 2)
    if jia_receipt.stage >= 2:
        report["events"].append(_event("末次闭馆体验", "甲", "granted",
                                       basis="读完两段"))
    else:
        report["events"].append(_event("末次闭馆体验", "甲", "deferred",
                                       basis="未读完两段",
                                       deferred_to="顺延课次"))
    # 乙 only has segment one -> closing deferred, never backfilled
    report["events"].append(_event("末次闭馆体验", "乙", "deferred",
                                   basis="仅有第一段",
                                   deferred_to="顺延课次", backfilled=False))

    # per-group outcome
    report["groups"]["甲"].update({
        "stage": jia_receipt.stage,
        "pages": jia_receipt.delivered_pages(),
        "complete": jia_receipt.stage >= 2,
    })
    report["groups"]["乙"].update({
        "stage": yi_receipt.stage,
        "pages": yi_receipt.delivered_pages(),
        "complete": False,
        "practice": any(e["group"] == "乙" and e["event"] == "午间练习"
                        and e["status"] == "granted" for e in report["events"]),
    })

    report["no_unclaimed_leak"] = _no_leak(
        desk, [_empty(lib, "probe"), jia_old, yi_receipt])
    report["from_nos"] = [e["from_no"] for e in report["emissions"]]
    return report


def run_extra_group(lib: Library, *, seg1: str = SEG1,
                    seg2: str = SEG2) -> dict:
    """Another roster + a ticket that actually picked: claim it at the desk.

    Leaves a lookup-able ``from_no`` for the page actually handed over and a
    completion record for the group.
    """
    ticket = "bing-ticket"
    prior = pick_prior(lib, ticket, seg1)          # really picked before today
    desk = TeachingDesk(lib)
    desk.open_slot("S-morning", teacher_present=True)
    prep = desk.prepare(ticket, prior, seg2, group="丙", slot="S-morning")
    report = {
        "roster": {"group": "丙", "tickets": [ticket]},
        "entry": {"ticket": ticket, "stage": prior.stage,
                  "pages": prior.delivered_pages()},
        "prep": prep.summary(),
        "emissions": [],
        "completion": {},
    }
    if prep.ok:
        receipt, em = desk.claim(ticket, prior, seg2, group="丙",
                                 session="S-morning", slot="S-morning",
                                 student_present=True)
        report["emissions"].append(em.summary())
        report["completion"] = desk.completion(receipt, require_final=True)
    else:
        report["completion"] = {"ticket": ticket, "stage": prior.stage,
                                "complete": False, "reason": prep.reason}
    report["handed_over_ledger"] = desk.station.handed_over(ticket)
    return report
