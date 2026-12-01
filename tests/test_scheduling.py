"""座位与预约：承诺生命周期、改约、队列优先级、跨岗位隔离与同组合并。"""

import unittest

from workbench.model import AppointmentState, Status, Topic

try:
    from ._support import open_bench
except ImportError:  # discover 以顶层模块方式加载
    from _support import open_bench


class SchedulingLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.bench = open_bench()

    def test_initial_booking_is_north_case_only(self):
        apt = next(
            item for item in self.bench.scheduling.appointments
            if item.appointment_id == "apt-r08-S1"
        )
        self.assertEqual(apt.case_id, "case-r04")  # 不会错挂到 south 的 case-r13
        self.assertEqual(apt.state, AppointmentState.HELD)

    def test_refresh_keeps_promise_until_replacement_confirmed(self):
        state = self.bench.refresh_scheduling(at="2026-08-29T12:00")
        original = next(item for item in state.appointments if item.appointment_id == "apt-r08-S1")
        replacement = next(
            item for item in state.appointments
            if item.appointment_id == "apt-r08-S1->S3"
        )
        # 原座位在替换确认后才释放，缘由与历史完整保留
        self.assertEqual(original.state, AppointmentState.REPLACED)
        self.assertEqual(original.replacement_id, replacement.appointment_id)
        self.assertTrue(any(ev["event"] == "needs_reschedule" for ev in original.history))
        self.assertEqual(replacement.state, AppointmentState.HELD)
        self.assertEqual(replacement.slot_id, "S3")
        # S1 已释放，S3 承接
        ownership = {row["slot_id"]: row for row in self.bench.scheduler.seat_ownership(state)}
        self.assertEqual(ownership["S1"]["occupied"], 0)
        self.assertEqual(ownership["S3"]["holders"][0]["case_id"], "case-r04")
        # 改约原因写明 S1 查不了新疑点
        events = self.bench.events_view()
        self.assertEqual(events[0]["event_type"], "needs_reschedule")
        self.assertIn("无法核查新疑点", events[0]["note"])

    def test_refresh_is_idempotent(self):
        first = self.bench.refresh_scheduling(at="2026-08-29T12:00")
        held_first = [a.appointment_id for a in first.appointments if a.state == AppointmentState.HELD]
        second = self.bench.refresh_scheduling(at="2026-08-29T15:00")
        held_second = [a.appointment_id for a in second.appointments if a.state == AppointmentState.HELD]
        self.assertEqual(held_first, held_second)

    def test_release_when_no_doubts_remain(self):
        # 构造一个全通过的评估：临时把 r04 疑点清空后复查
        assessment = self.bench.assessments["case-r04"]
        saved = list(assessment.open_doubts)
        assessment.open_doubts = []
        assessment.overall = Status.PASS
        state = self.bench.refresh_scheduling(at="2026-08-29T12:00")
        apt = next(item for item in state.appointments if item.appointment_id == "apt-r08-S1")
        self.assertEqual(apt.state, AppointmentState.CANCELLED)
        self.assertTrue(any(ev["event"] == "released" for ev in apt.history))
        assessment.open_doubts = saved

    def test_withdrawal_releases_seat(self):
        self.bench.refresh_scheduling(at="2026-08-29T12:00")
        self.bench.confirm_withdrawal("case-r04", at="2026-08-29T18:00")
        state = self.bench.scheduling
        self.assertNotIn("case-r04", state.queue_order)
        self.assertTrue(
            all(
                item.state != AppointmentState.HELD or item.case_id != "case-r04"
                for item in state.appointments
            )
        )


class QueuePriorityTests(unittest.TestCase):
    def setUp(self):
        self.bench = open_bench()

    def test_on_time_cases_before_overdue_only_cases(self):
        queue = self.bench.scheduling.queue_order
        # r05、r13 可在截止前由 S1/S2 承接；r14 的志愿疑点只能去逾期的 S3
        self.assertLess(queue.index("case-r05"), queue.index("case-r14"))
        self.assertLess(queue.index("case-r13"), queue.index("case-r14"))
        view = {row["case_id"]: row for row in self.bench.desk_view()["next_actions"]}
        self.assertFalse(view["case-r05"]["only_overdue_option"])
        self.assertTrue(view["case-r14"]["only_overdue_option"])

    def test_same_priority_follows_first_seen_order(self):
        queue = self.bench.scheduling.queue_order
        on_time = [case_id for case_id in queue if case_id in ("case-r05", "case-r13")]
        self.assertEqual(on_time, ["case-r05", "case-r13"])  # received_order 5 < 13

    def test_cross_namespace_cases_never_share_doubts_or_bookings(self):
        # 甲的北案有预约，南案没有；北案补件不会解除南案疑点
        north = self.bench.assessments["case-r04"]
        south = self.bench.assessments["case-r13"]
        self.assertTrue(north.open_doubts)
        self.assertTrue(south.open_doubts)
        north_apt = [
            item for item in self.bench.scheduling.appointments if item.case_id == "case-r04"
        ]
        south_apt = [
            item for item in self.bench.scheduling.appointments if item.case_id == "case-r13"
        ]
        self.assertTrue(north_apt)
        self.assertEqual(south_apt, [])


class JointVerificationTests(unittest.TestCase):
    def test_same_group_items_can_share_one_seat_within_capacity(self):
        # S3 容量 2 且覆盖全部能力：同组两个个案可共用一个座位
        bench = open_bench()
        state = bench.scheduling
        s3 = next(slot for slot in state.slots if slot.slot_id == "S3")
        self.assertEqual(s3.capacity, 2)
        self.assertEqual(
            {topic.value for topic in s3.capabilities},
            {"education", "grassroots", "service_location", "volunteer"},
        )
        # 直接验证占用统计允许在容量内合并
        self.assertLessEqual(
            bench.scheduler._occupancy(state, "S3") + 1,
            s3.capacity,
        )


if __name__ == "__main__":
    unittest.main()
