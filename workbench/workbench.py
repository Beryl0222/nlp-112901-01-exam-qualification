"""工作台门面：串联规则、评估与调度，并提供可反复办件的持久化状态。"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .evaluator import Evaluator
from .loader import Inbox
from .materials import CaseFile, MaterialExtractor
from .model import (
    Appointment,
    AppointmentState,
    CaseAssessment,
    LedgerEvent,
    Slot,
    Topic,
)
from .requirements import EffectiveSet, build_effective_sets
from .scheduling import Scheduler, SchedulingState
from .textutil import TextSpan


class Workbench:
    def __init__(self, inbox: Inbox, state_dir: str | Path | None = None):
        self.inbox = inbox
        self.state_dir = Path(state_dir) if state_dir else None
        self.effective_sets: dict[str, EffectiveSet] = build_effective_sets(inbox)
        self.case_files: list[CaseFile] = MaterialExtractor(inbox).build_case_files()
        self.case_by_id = {f"case-{item.submission_id}": item for item in self.case_files}
        self.case_by_applicant: dict[str, list[str]] = {}
        for item in self.case_files:
            self.case_by_applicant.setdefault(item.applicant, []).append(
                f"case-{item.submission_id}"
            )

        self.scheduler = Scheduler(inbox)
        self.deadline_iso = self.scheduler.parse_deadline()
        self.assessments: dict[str, CaseAssessment] = {}
        self._assess_all()

        slots = self.scheduler.parse_slots(self.deadline_iso)
        appointments = self.scheduler.parse_initial_appointments(
            self.case_by_applicant, self.assessments
        )
        self.scheduling = SchedulingState(
            slots=slots,
            appointments=appointments,
            queue_order=self.scheduler.initial_queue(
                list(self.case_by_id), self.assessments, appointments
            ),
            events=[],
            deadline_iso=self.deadline_iso,
        )

    # ------------------------------------------------------------------
    # 构建与持久化
    # ------------------------------------------------------------------
    @classmethod
    def open(cls, package_path: str | Path, state_dir: str | Path | None = None) -> "Workbench":
        return cls(Inbox.load(package_path), state_dir)

    @classmethod
    def resume(cls, package_path: str | Path, state_dir: str | Path) -> "Workbench":
        """从资料包重建规则与评估，并恢复已保存的座位/预约/流水快照。"""
        bench = cls(Inbox.load(package_path), state_dir)
        state_file = Path(state_dir) / "workbench_state.json"
        payload = json.loads(state_file.read_text(encoding="utf-8"))
        bench.scheduling = cls._restore_scheduling(payload["scheduling"])
        return bench

    @staticmethod
    def _restore_scheduling(payload: dict) -> SchedulingState:
        slots = [
            Slot(
                record_id=item["record_id"],
                slot_id=item["slot_id"],
                title=item["title"],
                starts_on=item["starts_on"],
                starts_at=item["starts_at"],
                capacity=item["capacity"],
                capabilities=[Topic(value) for value in item["capabilities"]],
                span=TextSpan(**item["source"]),
                overdue=item["overdue"],
            )
            for item in payload["slots"]
        ]
        appointments = [
            Appointment(
                appointment_id=item["appointment_id"],
                slot_id=item["slot_id"],
                case_id=item["case_id"],
                state=AppointmentState(item["state"]),
                created_from_receipt=item["created_from_receipt"],
                reason=item["reason"],
                history=item["history"],
                replacement_id=item["replacement_id"],
            )
            for item in payload["appointments"]
        ]
        events = [LedgerEvent(**item) for item in payload["events"]]
        return SchedulingState(
            slots=slots,
            appointments=appointments,
            queue_order=list(payload["queue_order"]),
            events=events,
            deadline_iso=payload["deadline_iso"],
        )

    def _assess_all(self) -> None:
        evaluator = Evaluator(self.inbox, self.effective_sets, self.deadline_iso)
        for case_file in self.case_files:
            assessment = evaluator.assess(case_file)
            self.assessments[assessment.case_id] = assessment

    def save_state(self) -> Path:
        if self.state_dir is None:
            raise ValueError("未配置 state_dir，无法持久化")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        target = self.state_dir / "workbench_state.json"
        payload = {
            "deadline_iso": self.deadline_iso,
            "assessments": {
                case_id: item.to_dict() for case_id, item in self.assessments.items()
            },
            "case_files": {item.submission_id: item.to_dict() for item in self.case_files},
            "effective_sets": {
                key: {
                    "namespace": value.namespace,
                    "position": value.position,
                    "requirements": [req.to_dict() for req in value.requirements],
                    "annex_rules": [rule.to_dict() for rule in value.annex_rules],
                    "amendments": [amend.to_dict() for amend in value.amendments],
                    "disputed_topics": [topic.value for topic in value.disputed_topics],
                }
                for key, value in self.effective_sets.items()
            },
            "scheduling": self.scheduling.to_dict(),
        }
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    # ------------------------------------------------------------------
    # 办件动作
    # ------------------------------------------------------------------
    def refresh_scheduling(self, *, at: str) -> SchedulingState:
        return self.scheduler.reevaluate(self.scheduling, self.assessments, at=at)

    def confirm_withdrawal(self, case_id: str, *, at: str, note: str = "申请人退出") -> None:
        """申请人退出：释放其改约中/持有的座位。"""
        for appointment in self.scheduling.appointments:
            if appointment.case_id != case_id:
                continue
            if appointment.state in (AppointmentState.HELD, AppointmentState.NEEDS_RESCHEDULE):
                appointment.state = AppointmentState.CANCELLED
                appointment.history.append({"event": "withdrawn", "at": at, "note": note})
                self.scheduling.events.append(
                    LedgerEvent(
                        seq=len(self.scheduling.events) + 1,
                        event_type="withdrawn",
                        case_id=case_id,
                        at=at,
                        note=note,
                        refs=[appointment.slot_id],
                        receipt_id=appointment.created_from_receipt,
                    )
                )
        self.scheduling.queue_order = [
            item for item in self.scheduling.queue_order if item != case_id
        ]

    # ------------------------------------------------------------------
    # 咨询台视图
    # ------------------------------------------------------------------
    def case_view(self, case_id: str) -> dict:
        case_file = self.case_by_id[case_id]
        assessment = self.assessments[case_id]
        appointments = [
            item.to_dict()
            for item in self.scheduling.appointments
            if item.case_id == case_id
        ]
        return {
            "case_file": case_file.to_dict(),
            "assessment": assessment.to_dict(),
            "appointments": appointments,
        }

    def rules_view(self, namespace: str, position: str) -> dict:
        effective = self.effective_sets[f"{namespace}::{position}"]
        return {
            "namespace": effective.namespace,
            "position": effective.position,
            "requirements": [item.to_dict() for item in effective.requirements],
            "annex_rules": [item.to_dict() for item in effective.annex_rules],
            "amendments": [item.to_dict() for item in effective.amendments],
            "disputed_topics": [item.value for item in effective.disputed_topics],
        }

    def desk_view(self) -> dict:
        return {
            "deadline_iso": self.deadline_iso,
            "next_actions": self.scheduler.next_actions_view(
                self.scheduling, self.assessments
            ),
            "seat_ownership": self.scheduler.seat_ownership(self.scheduling),
            "queue_order": list(self.scheduling.queue_order),
        }

    def receipt_view(self, receipt_id: str) -> dict:
        return self.scheduler.receipt_trace(self.scheduling, receipt_id)

    def events_view(self) -> list[dict]:
        return [item.to_dict() for item in self.scheduling.events]
