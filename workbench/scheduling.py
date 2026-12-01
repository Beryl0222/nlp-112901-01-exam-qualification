"""核验座位与预约调度。

承诺纪律（与咨询台业务口径一致）：

* 已有预约是对申请人的承诺。公告变化后先复查原座位还能不能查当前疑点：
  能查则保留；无疑点则释放；不能查则标记 ``needs_reschedule`` 并保留原座位、
  原承诺与缘由，直到确认替换或申请人退出，才真正释放。
* 队列优先级：截止前可办结的同组个案先于只能逾期的个案；同等情况按首次进入
  待核验的先后（来件 ``received_order``）。
* 一个人投报互不相干的岗位（不同 namespace/岗位组）时，个案独立，补件不互相
  解除疑点；经确认能同时核验的同组事项可共用一个座位（受座位容量约束）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .loader import Inbox
from .model import (
    Appointment,
    AppointmentState,
    CaseAssessment,
    LedgerEvent,
    Slot,
    Status,
    Topic,
)

_CAP_RE = re.compile(r"可核(?P<n>[一二两三四五六\d]+)人")
_TIME_RE = re.compile(r"(?P<date>\d{1,2}月\d{1,2}日)(?P<time>\d+时)")
_DEADLINE_RE = re.compile(r"截止时间为(?P<date>\d{1,2}月\d{1,2}日)(?P<time>\d+时)")
_SLOT_ID_RE = re.compile(r"(S\d+)")
_BOOK_RE = re.compile(r"([甲乙丙丁戊己庚辛壬癸])已预约(S\d+)")
_CAPABILITY_KEYWORDS = [
    ("教育", Topic.EDUCATION),
    ("基层", Topic.GRASSROOTS),
    ("服务地", Topic.SERVICE_LOCATION),
    ("志愿", Topic.VOLUNTEER),
]
_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}


def _num(token: str) -> int:
    return int(token) if token.isdigit() else _CN_NUM[token]


def _date_iso(record_id: str, text: str, needle: str, year: int) -> tuple[str, str]:
    from .textutil import parse_cn_date

    match = _TIME_RE.search(needle)
    if not match:
        raise ValueError(f"{record_id} 座位时间无法识别：{needle}")
    ref = parse_cn_date(record_id, text, match.group("date"), default_year=year)
    return ref.iso, match.group("time")


@dataclass
class SchedulingState:
    """调度模块的可持久化状态。"""

    slots: list[Slot]
    appointments: list[Appointment]
    queue_order: list[str]
    events: list[LedgerEvent]
    deadline_iso: str

    def to_dict(self) -> dict:
        return {
            "deadline_iso": self.deadline_iso,
            "slots": [item.to_dict() for item in self.slots],
            "appointments": [item.to_dict() for item in self.appointments],
            "queue_order": list(self.queue_order),
            "events": [item.to_dict() for item in self.events],
        }


class Scheduler:
    def __init__(self, inbox: Inbox, default_year: int = 2026):
        self.inbox = inbox
        self.year = default_year
        self._seq = 0

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def parse_deadline(self) -> str:
        for record in self.inbox.by_kind("receipt"):
            match = _DEADLINE_RE.search(record["text"])
            if match:
                from .textutil import parse_cn_date

                ref = parse_cn_date(
                    record["id"], record["text"], match.group("date"), default_year=self.year
                )
                hour = int(match.group("time").rstrip("时"))
                return f"{ref.iso}T{hour:02d}:00"
        raise ValueError("回执中没有截止时间")

    def parse_slots(self, deadline_iso: str) -> list[Slot]:
        deadline_day = deadline_iso[:10]
        slots: list[Slot] = []
        for record in self.inbox.by_kind("slot"):
            text = record["text"]
            starts_on, starts_at = _date_iso(record["id"], text, text, self.year)
            cap_match = _CAP_RE.search(text)
            capacity = _num(cap_match.group("n")) if cap_match else 1
            capabilities = [topic for word, topic in _CAPABILITY_KEYWORDS if word in text]
            if "全部资质" in text:
                capabilities = [
                    Topic.EDUCATION,
                    Topic.GRASSROOTS,
                    Topic.SERVICE_LOCATION,
                    Topic.VOLUNTEER,
                ]
            label_match = _SLOT_ID_RE.search(record["title"])
            slot_label = label_match.group(1) if label_match else record["id"]
            slots.append(
                Slot(
                    record_id=record["id"],
                    slot_id=slot_label,
                    title=record["title"],
                    starts_on=starts_on,
                    starts_at=starts_at,
                    capacity=capacity,
                    capabilities=capabilities,
                    span=self.inbox.span(record["id"], text),
                    overdue=starts_on > deadline_day,
                )
            )
        return slots

    def parse_initial_appointments(
        self,
        case_by_applicant: dict[str, str],
        assessments: dict[str, CaseAssessment],
    ) -> list[Appointment]:
        appointments: list[Appointment] = []
        for record in self.inbox.by_kind("receipt"):
            text = record["text"]
            receipt_ns = record["namespace"]
            for match in _BOOK_RE.finditer(text):
                applicant, slot_id = match.groups()
                # 同名申请人可能跨 namespace 投报互不相干的岗位；
                # 回执的承诺只属于回执受理范围内的个案。
                case_id = next(
                    (
                        candidate
                        for candidate in case_by_applicant.get(applicant, [])
                        if candidate in assessments
                        and self.inbox.get(candidate.removeprefix("case-"))["namespace"]
                        == receipt_ns
                    ),
                    None,
                )
                if case_id is None:
                    continue
                reason = f"回执 {record['id']} 原话：{match.group(0)}，申请人已确认到场"
                appointments.append(
                    Appointment(
                        appointment_id=f"apt-{record['id']}-{slot_id}",
                        slot_id=slot_id,
                        case_id=case_id,
                        state=AppointmentState.HELD,
                        created_from_receipt=record["id"],
                        reason=reason,
                        history=[
                            {
                                "event": "booked",
                                "receipt_id": record["id"],
                                "note": reason,
                                "source": self.inbox.span(record["id"], match.group(0)).to_dict(),
                            }
                        ],
                    )
                )
        return appointments

    def initial_queue(
        self,
        case_ids: list[str],
        assessments: dict[str, CaseAssessment],
        held_appointments: list[Appointment] | None = None,
    ) -> list[str]:
        """首次进入待核验的先后：有疑点且无有效预约者，按 submission 的 received_order。"""
        held_ids = (
            {item.case_id for item in held_appointments if item.state == AppointmentState.HELD}
            if held_appointments
            else set()
        )
        waiting = [
            case_id
            for case_id in case_ids
            if assessments[case_id].open_doubts and case_id not in held_ids
        ]
        return sorted(
            waiting,
            key=lambda case_id: self.inbox.get(case_id.removeprefix("case-"))["received_order"],
        )

    # ------------------------------------------------------------------
    # 复查与改约
    # ------------------------------------------------------------------
    def reevaluate(
        self,
        state: SchedulingState,
        assessments: dict[str, CaseAssessment],
        *,
        at: str,
    ) -> SchedulingState:
        """公告/补件变化后复查全部预约与队列。"""
        self._seq = len(state.events)
        active = [item for item in state.appointments if item.state == AppointmentState.HELD]

        for appointment in active:
            assessment = assessments.get(appointment.case_id)
            if assessment is None:
                continue
            slot = self._slot(state, appointment.slot_id)
            if not assessment.open_doubts and assessment.overall == Status.PASS:
                self._release(state, appointment, assessment, at, "已无疑点，办结释放座位")
                continue
            uncovered = [topic for topic in assessment.open_doubts if topic not in slot.capabilities]
            if not uncovered:
                self._note_keep(state, appointment, assessment, at)
            else:
                self._mark_reschedule(state, appointment, slot, uncovered, at)

        self._try_replacements(state, assessments, at)
        state.queue_order = self._rebuild_queue(state, assessments)
        return state

    def _slot(self, state: SchedulingState, slot_id: str) -> Slot:
        return next(item for item in state.slots if item.slot_id == slot_id)

    def _occupancy(self, state: SchedulingState, slot_id: str) -> int:
        return sum(
            1
            for item in state.appointments
            if item.slot_id == slot_id and item.state in (AppointmentState.HELD,)
        )

    def _release(
        self,
        state: SchedulingState,
        appointment: Appointment,
        assessment: CaseAssessment,
        at: str,
        note: str,
    ) -> None:
        appointment.state = AppointmentState.CANCELLED
        appointment.history.append({"event": "released", "at": at, "note": note})
        state.events.append(
            LedgerEvent(
                seq=self._next_seq(),
                event_type="seat_released",
                case_id=appointment.case_id,
                at=at,
                note=note,
                refs=[appointment.slot_id],
            )
        )

    def _note_keep(
        self,
        state: SchedulingState,
        appointment: Appointment,
        assessment: CaseAssessment,
        at: str,
    ) -> None:
        topics = "、".join(topic.value for topic in assessment.open_doubts)
        note = f"复查后原座位仍可核查新疑点（{topics}），保留原承诺"
        appointment.history.append({"event": "kept", "at": at, "note": note})
        state.events.append(
            LedgerEvent(
                seq=self._next_seq(),
                event_type="appointment_kept",
                case_id=appointment.case_id,
                at=at,
                note=note,
                refs=[appointment.slot_id],
                receipt_id=appointment.created_from_receipt,
            )
        )

    def _mark_reschedule(
        self,
        state: SchedulingState,
        appointment: Appointment,
        slot: Slot,
        uncovered: list[Topic],
        at: str,
    ) -> None:
        appointment.state = AppointmentState.NEEDS_RESCHEDULE
        note = (
            f"原座位 {slot.slot_id}（来件 {slot.record_id}）能力为 {[t.value for t in slot.capabilities]}，"
            f"无法核查新疑点 {[t.value for t in uncovered]}；原承诺与缘由保留，"
            "待确认替换或退出后再释放原座位"
        )
        appointment.reason = appointment.reason + " || " + note
        appointment.history.append({"event": "needs_reschedule", "at": at, "note": note})
        state.events.append(
            LedgerEvent(
                seq=self._next_seq(),
                event_type="needs_reschedule",
                case_id=appointment.case_id,
                at=at,
                note=note,
                refs=[appointment.slot_id],
                receipt_id=appointment.created_from_receipt,
            )
        )

    def _try_replacements(
        self,
        state: SchedulingState,
        assessments: dict[str, CaseAssessment],
        at: str,
    ) -> None:
        pending = [
            item
            for item in state.appointments
            if item.state == AppointmentState.NEEDS_RESCHEDULE
        ]
        # 先按首次进入待核验的先后处理，保证同优先级个案的座位分配确定
        pending.sort(
            key=lambda item: self.inbox.get(
                item.case_id.removeprefix("case-")
            )["received_order"]
        )
        for appointment in pending:
            assessment = assessments[appointment.case_id]
            target = self._find_replacement(state, assessment, appointment)
            if target is None:
                continue
            new_id = f"{appointment.appointment_id}->{target.slot_id}"
            appointment.state = AppointmentState.REPLACED
            appointment.replacement_id = new_id
            appointment.history.append(
                {
                    "event": "replaced",
                    "at": at,
                    "note": f"改约至 {target.slot_id}，原座位随即释放",
                    "new_appointment_id": new_id,
                }
            )
            state.appointments.append(
                Appointment(
                    appointment_id=new_id,
                    slot_id=target.slot_id,
                    case_id=appointment.case_id,
                    state=AppointmentState.HELD,
                    created_from_receipt=appointment.created_from_receipt,
                    reason=f"由 {appointment.slot_id} 改约：覆盖 {[t.value for t in assessment.open_doubts]}",
                    history=[
                        {
                            "event": "booked_by_reschedule",
                            "at": at,
                            "note": f"替换 {appointment.appointment_id}，承接原回执承诺",
                        }
                    ],
                )
            )
            state.events.append(
                LedgerEvent(
                    seq=self._next_seq(),
                    event_type="rescheduled",
                    case_id=appointment.case_id,
                    at=at,
                    note=f"{appointment.slot_id} -> {target.slot_id}",
                    refs=[appointment.slot_id, target.slot_id],
                    receipt_id=appointment.created_from_receipt,
                )
            )

    def _find_replacement(
        self,
        state: SchedulingState,
        assessment: CaseAssessment,
        appointment: Appointment,
    ) -> Slot | None:
        needed = set(assessment.open_doubts)
        candidates = [
            slot
            for slot in state.slots
            if needed.issubset(set(slot.capabilities))
            and self._occupancy(state, slot.slot_id) < slot.capacity
            and slot.slot_id != appointment.slot_id
        ]
        if not candidates:
            return None
        # 截止前优先；同档按座位时间先后
        return sorted(candidates, key=lambda slot: (slot.overdue, slot.starts_on, slot.starts_at))[0]

    def _rebuild_queue(
        self, state: SchedulingState, assessments: dict[str, CaseAssessment]
    ) -> list[str]:
        waiting = [
            case_id
            for case_id in assessments
            if assessments[case_id].open_doubts
            and not self._has_held_appointment(state, case_id)
        ]
        # 优先级：截止前可办结的同组个案先于只能逾期的个案；
        # 同等情况按首次进入待核验的先后（来件 received_order）。
        return sorted(
            waiting,
            key=lambda case_id: (
                self._only_overdue(state, assessments[case_id]),
                self.inbox.get(case_id.removeprefix("case-"))["received_order"],
            ),
        )

    def _has_held_appointment(self, state: SchedulingState, case_id: str) -> bool:
        return any(
            item.case_id == case_id and item.state == AppointmentState.HELD
            for item in state.appointments
        )

    def _only_overdue(self, state: SchedulingState, assessment: CaseAssessment) -> bool:
        needed = set(assessment.open_doubts)
        on_time = [
            slot
            for slot in state.slots
            if not slot.overdue and needed.issubset(set(slot.capabilities))
        ]
        return not on_time

    # ------------------------------------------------------------------
    # 查询视图
    # ------------------------------------------------------------------
    def seat_ownership(self, state: SchedulingState) -> list[dict]:
        rows = []
        for slot in state.slots:
            holders = [
                item
                for item in state.appointments
                if item.slot_id == slot.slot_id and item.state == AppointmentState.HELD
            ]
            rows.append(
                {
                    "slot_id": slot.slot_id,
                    "source_record": slot.record_id,
                    "title": slot.title,
                    "starts_on": slot.starts_on,
                    "starts_at": slot.starts_at,
                    "overdue": slot.overdue,
                    "capabilities": [topic.value for topic in slot.capabilities],
                    "capacity": slot.capacity,
                    "occupied": len(holders),
                    "holders": [
                        {"case_id": item.case_id, "appointment_id": item.appointment_id}
                        for item in holders
                    ],
                }
            )
        return rows

    def receipt_trace(self, state: SchedulingState, receipt_id: str) -> dict:
        """按已发回执查当时说明，以及此后为何改约。"""
        linked = [
            item
            for item in state.appointments
            if item.created_from_receipt == receipt_id
        ]
        receipt = self.inbox.get(receipt_id)
        return {
            "receipt_id": receipt_id,
            "receipt_text": receipt["text"],
            "appointments": [item.to_dict() for item in linked],
            "events": [
                item.to_dict()
                for item in state.events
                if item.receipt_id == receipt_id
            ],
        }

    def next_actions_view(
        self, state: SchedulingState, assessments: dict[str, CaseAssessment]
    ) -> list[dict]:
        rows = []
        for case_id in state.queue_order:
            assessment = assessments.get(case_id)
            if assessment is None:
                continue
            held = next(
                (
                    item
                    for item in state.appointments
                    if item.case_id == case_id and item.state == AppointmentState.HELD
                ),
                None,
            )
            rows.append(
                {
                    "case_id": case_id,
                    "applicant": assessment.applicant,
                    "position": assessment.position,
                    "overall": assessment.overall.value,
                    "open_doubts": [topic.value for topic in assessment.open_doubts],
                    "held_slot": held.slot_id if held else None,
                    "needs_reschedule": any(
                        item.case_id == case_id
                        and item.state == AppointmentState.NEEDS_RESCHEDULE
                        for item in state.appointments
                    ),
                    "next_actions": assessment.next_actions,
                    "required_evidence": assessment.required_evidence,
                    "only_overdue_option": self._only_overdue(state, assessment),
                }
            )
        return rows
