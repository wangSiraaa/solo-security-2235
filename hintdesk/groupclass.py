"""Group-class orchestration on top of the honest issuance engine.

This module models the *teaching desk* of a group class.  It deliberately
reuses the existing entry points -- ``Engine``, ``InnerOffice``, ``Station``,
``Receipt`` and ``Curator`` -- and adds only the bookkeeping the class needs:

* **single teaching desk** -- one live office, one physical material set;
* **slots** -- a desk is only open in a named slot, and a teacher may be absent;
* **teacher preparation vs. actual claim** -- a teacher may *prepare* ("续领挡位")
  a continuation for an old ticket but may never claim a page on the student's
  behalf;
* **continuation commitment** -- an old ticket may only claim a later pickup if
  that continuation was actually prepared in an open, teacher-present slot;
* **seen-content deduction** -- a group is never handed content it has already
  seen (a desk-level guard, stricter than the base engine);
* **entitlement gating** -- a group still waiting for its class opening cannot
  see later pages;
* **serial-numbered audit trail** -- every actual issuance gets a ``from_no``
  (从号) so the pages and completion records can be looked up afterwards.

The class layer never invents a page and never promises a continuation it has
not verified against the current material ledger.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .content import Library
from .curator import Curator
from .desk import InnerOffice
from .engine import PICKUP, Engine
from .receipts import Receipt
from .station import OfficeRouteAdapter, Station

__all__ = [
    "DeskError", "Group", "Commitment", "Emission", "TeachingDesk",
    "audit_admission",
]


# --------------------------------------------------------------------------- #
# small value types
# --------------------------------------------------------------------------- #
class DeskError(Exception):
    """The desk cannot honestly honour this request."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason if not detail else f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Group:
    name: str
    tickets: tuple[str, ...]          # the roster, in registration order


@dataclass(frozen=True)
class Commitment:
    """A prepared continuation (teacher-side; no page handed over yet)."""

    ticket: str
    group: str
    wording: str
    slot: str
    stage: int
    content: str | None
    ok: bool
    reason: str = ""

    def summary(self) -> dict:
        return {"ticket": self.ticket, "group": self.group,
                "wording": self.wording, "slot": self.slot,
                "stage": self.stage, "ok": self.ok, "reason": self.reason}


@dataclass(frozen=True)
class Emission:
    """An actual page handed over by the desk, with a lookup serial."""

    from_no: str
    ticket: str
    group: str
    session: str
    slot: str
    wording: str
    status: str
    content: str
    text: str
    stage: int

    def summary(self) -> dict:
        return {"from_no": self.from_no, "ticket": self.ticket,
                "group": self.group, "session": self.session, "slot": self.slot,
                "wording": self.wording, "status": self.status,
                "content": self.content, "text": self.text, "stage": self.stage}


# --------------------------------------------------------------------------- #
# teaching desk
# --------------------------------------------------------------------------- #
class TeachingDesk:
    """One live office, one physical material set, serial-numbered issuance."""

    def __init__(self, lib: Library, *, material: Iterable[str] = ()):
        self.lib = lib
        self.office = InnerOffice(lib, withheld=material)
        self.engine = self.office.engine
        self.station = Station(OfficeRouteAdapter(self.office))

        self.slots: dict[str, bool | None] = {}     # slot -> teacher present
        self.preps: list[Commitment] = []
        self.emissions: list[Emission] = []
        self.arrivals: list[dict] = []
        self.waits: list[dict] = []
        self.aids_holder: str | None = None
        self.aids_until: str | None = None
        self._from = 0

    # -- slots --------------------------------------------------------------
    def open_slot(self, slot: str, *, teacher_present: bool = True) -> None:
        self.slots[slot] = teacher_present

    def close_slot(self, slot: str) -> None:
        self.slots.pop(slot, None)

    def _require_open(self, slot: str) -> bool | None:
        if slot not in self.slots:
            raise DeskError("slot_closed", f"slot {slot!r} is not open")
        return self.slots[slot]

    def arrive(self, group: str, slot: str, *, student_present: bool = True) -> None:
        self.arrivals.append({"group": group, "slot": slot,
                              "student_present": student_present})

    def note_wait(self, group: str, since: str, until: str) -> None:
        self.waits.append({"group": group, "from": since, "until": until})

    # -- physical aids ------------------------------------------------------
    def occupy_aids(self, group: str, contents: Iterable[str], *,
                    until: str | None = None) -> None:
        """The single physical set is taken by a group until its class ends."""
        if self.aids_holder not in (None, group):
            raise DeskError("aids_busy", f"{self.aids_holder!r} still holds the aids")
        for c in contents:
            self.office.withhold(c, note=f"aids occupied by {group}")
        self.aids_holder = group
        self.aids_until = until

    def release_aids(self, contents: Iterable[str]) -> None:
        for c in contents:
            self.office.restore(c)
        self.aids_holder = None
        self.aids_until = None

    # -- seen-content deduction --------------------------------------------
    @staticmethod
    def seen(receipt: Receipt) -> set[str]:
        return {d["content"] for d in receipt.delivered_pages()}

    # -- entitlement gating -------------------------------------------------
    def menu(self, receipt: Receipt, *, max_stage: int = 2) -> list[dict]:
        """The pages a group may currently see.

        A group still waiting for its opening (``max_stage < 1``) sees nothing;
        with ``max_stage == 1`` it sees stage-one pickups but not the back page.
        """
        rows = self.office.menu(receipt)
        out = []
        for row in rows:
            if row["kind"] == "final":
                if max_stage < 2:
                    continue
            else:  # pickup
                if max_stage < 1:
                    continue
            out.append(row)
        return out

    # -- completion planning -----------------------------------------------
    def completion_plan(self, receipt: Receipt, *,
                        pickups: Iterable[str],
                        finals: Iterable[str] = (),
                        require_final: bool = False,
                        seen: set[str] | None = None) -> dict:
        """Is there an honest, completion-guaranteed continuation?

        Walks the still-consistent state under the round's truth, only taking
        *delivered*, *unseen*, *useful & safe* pickups, then (if required) a
        delivered final.  Returns ``{"ok", "path", "reason"}``.
        """
        pickups = list(pickups)
        finals = list(finals)
        seen = set(seen if seen is not None else self.seen(receipt))
        world = self.lib.truth
        path: list[dict] = []

        def walk(prefix, seen_now: set[str]) -> bool:
            stage = self.engine.stage(prefix)
            answers = len(self.engine.candidate_answers(prefix))
            if stage < 2:
                for w in pickups:
                    s = self.engine.decide(world, prefix, w)
                    if not s.delivered_flag or s.content in seen_now:
                        continue
                    after = len(self.engine.candidate_answers(prefix + (s,)))
                    if not (after < answers and after >= 2):
                        continue
                    path.append({"wording": w, "status": s.status,
                                 "content": s.content, "stage": stage + 1})
                    if walk(prefix + (s,), seen_now | {s.content}):
                        return True
                    path.pop()
                return False
            if not require_final:
                return True
            for f in finals:
                s = self.engine.decide(world, prefix, f)
                if s.delivered_flag and s.content not in seen_now:
                    path.append({"wording": f, "status": s.status,
                                 "content": s.content, "stage": stage})
                    return True
            return False

        ok = walk(receipt.transcript, seen)
        if not ok:
            path.clear()
            return {"ok": False, "path": [], "reason": "no_completion_path"}
        return {"ok": True, "path": path, "reason": ""}

    # -- teacher preparation -----------------------------------------------
    def prepare(self, ticket: str, receipt: Receipt, wording: str, *,
                group: str = "", slot: str) -> Commitment:
        """Prepare a continuation without handing anything over.

        Honest only if the continuation is *actually* deliverable right now:
        the slot is open, the teacher is present, the engine will deliver it,
        it is not already seen, and its material is held.
        """
        present = self._require_open(slot)
        if not present:
            return Commitment(ticket, group, wording, slot, receipt.stage,
                              None, False, "teacher_absent")

        stage = receipt.stage
        seen = self.seen(receipt)
        step = self.engine.decide(self.lib.truth, receipt.transcript, wording)
        content = step.content

        if not step.delivered_flag:
            reason = step.reason or step.status
            return Commitment(ticket, group, wording, slot, stage, None, False,
                              reason)
        if content in seen:
            return Commitment(ticket, group, wording, slot, stage, content,
                              False, "already_seen")
        if not self.engine.held(content):
            return Commitment(ticket, group, wording, slot, stage, content,
                              False, "no_material")
        # a pickup continuation must also remain useful & safe
        if self.engine.kind_of(wording) == PICKUP:
            after = len(self.engine.candidate_answers(receipt.transcript + (step,)))
            before = len(self.engine.candidate_answers(receipt.transcript))
            if not (after < before and after >= 2):
                return Commitment(ticket, group, wording, slot, stage, content,
                                  False, "useless")

        cmt = Commitment(ticket, group, wording, slot, stage, content, True)
        self.preps.append(cmt)
        return cmt

    def _has_prep(self, ticket: str, group: str, wording: str) -> Commitment | None:
        for c in reversed(self.preps):
            if c.ticket == ticket and c.group == group and c.wording == wording:
                return c
        return None

    # -- actual claim -------------------------------------------------------
    def claim(self, ticket: str, receipt: Receipt, wording: str, *,
              group: str = "", session: str = "", slot: str,
              student_present: bool) -> tuple[Receipt, Emission]:
        """Actually hand a page to a present student; returns the serial record."""
        self._require_open(slot)
        if not student_present:
            raise DeskError("cannot_deliver_on_behalf",
                            "the teacher may prepare but not claim for a student")

        # an old ticket continuing past stage 1 needs a prepared continuation
        if receipt.stage >= 1 and self.engine.kind_of(wording) == PICKUP:
            prep = self._has_prep(ticket, group, wording)
            if prep is None or not prep.ok:
                raise DeskError("continuation_not_prepared",
                                f"no verified continuation for {wording!r}")

        seen = self.seen(receipt)
        step = self.engine.decide(self.lib.truth, receipt.transcript, wording)
        if not step.delivered_flag:
            raise DeskError(step.reason or "not_deliverable",
                            f"{wording!r} delivers nothing")
        if step.content in seen:
            raise DeskError("already_seen",
                            "the group has already seen this content")
        if not self.engine.held(step.content):
            raise DeskError("no_material",
                            "the material for this page is not held")

        new_receipt, delivered, reason = self.station.ask(receipt, wording)
        if delivered is None:  # pragma: no cover - guarded above
            raise DeskError(reason or "not_deliverable")
        self._from += 1
        from_no = f"C-{self._from:04d}"
        em = Emission(from_no, ticket, group, session, slot, wording,
                      delivered.status, delivered.content,
                      delivered.delivered[0].text, new_receipt.stage)
        self.emissions.append(em)
        return new_receipt, em

    # -- audit --------------------------------------------------------------
    def emitted(self, ticket: str | None = None) -> list[dict]:
        return [e.summary() for e in self.emissions
                if ticket is None or e.ticket == ticket]

    def completion(self, receipt: Receipt, *, require_final: bool) -> dict:
        return {"ticket": receipt.ticket, "stage": receipt.stage,
                "complete": receipt.stage >= 2,
                "pages": receipt.delivered_pages()}


# --------------------------------------------------------------------------- #
# admission audit -- what did the original entry actually prove?
# --------------------------------------------------------------------------- #
def audit_admission(lib: Library, *, material: Iterable[str] = ()) -> dict:
    """Check precisely what ``Curator.admit`` proves for this library.

    It proves a *fresh* ticket has a two-useful-pickup path under the round's
    truth.  It does **not** prove that a ticket which already took one page can
    continue: the witness always starts from an empty transcript, and a back
    page's existence only says a fresh ticket can eventually reach it.

    Returns a structured, reviewable report with concrete inputs (the old
    ticket's actual first page -> whether a continuation exists).
    """
    cur = Curator(lib, material=material)
    rep = cur.admit()
    eng = Engine(lib, material=material)
    truth = lib.truth

    def fresh_receipt() -> Receipt:
        return Receipt.build(ticket="sample", library=lib.digest,
                             puzzle_id=lib.puzzle_id, transcript=())

    # 1. actually run the admitted witness on ONE sample ticket
    sample = fresh_receipt()
    witness = [w["wording"] for w in rep.witness]
    drove = []
    for w in witness:
        step = eng.decide(truth, sample.transcript, w)
        if step.delivered_flag:
            sample = sample.extend(step)
            drove.append({"wording": w, "status": step.status,
                          "content": step.content, "text": step.delivered[0].text})
    fresh_ok = len(drove) == 2 and sample.stage >= 2

    # 2. enumerate every first page the holder could actually have received in
    #    THIS round.  The desk knows the truth, so the page actually issued as a
    #    first pickup is the truth's step -- that is the real old-ticket input.
    low = len(eng.candidate_answers(()))
    history_inputs = []
    for w in eng.question_texts():
        s1 = eng.decide(truth, (), w)
        if not s1.delivered_flag:
            continue
        hist = fresh_receipt().extend(s1)
        cont = []
        for w2 in eng.question_texts():
            if w2 == w:
                continue
            s2 = eng.decide(truth, hist.transcript, w2)
            if not s2.delivered_flag:
                continue
            after1 = len(eng.candidate_answers(hist.transcript))
            after2 = len(eng.candidate_answers(hist.transcript + (s2,)))
            if after2 < after1 and after2 >= 2:
                cont.append(w2)
        history_inputs.append({
            "first_wording": w,
            "first_content": s1.content,
            "first_text": s1.delivered[0].text if s1.delivered else "",
            "continuation": cont,
            "continues": bool(cont),
        })
    dead = [x for x in history_inputs if not x["continues"]]

    # 3. is the *back page* reachable from the start, and does that imply old
    #    tickets can continue?  (No -- show the closest old-ticket state.)
    return {
        "puzzle_id": lib.puzzle_id,
        "material": sorted(set(material)),
        "question_count": len(eng.question_texts()),
        "fresh_candidates": low,
        "fresh_two_useful": rep.two_useful,
        "fresh_reason": rep.reason,
        "witness_wordings": witness,
        "sample_ticket": {"ticket": sample.ticket, "stage": sample.stage,
                          "delivered": drove, "legal_two_pickups": fresh_ok},
        "old_ticket_inputs": history_inputs,
        "old_ticket_dead_ends": dead,
        "proves": (
            "admission proves a fresh ticket can take two useful pickups; it "
            "does not prove an old ticket holding one page can continue "
            f"({len(dead)} first-page histories have no continuation)"
            if dead else
            "admission proves a fresh ticket can take two useful pickups; it "
            "does not prove an old ticket holding one page can continue"
        ),
    }
