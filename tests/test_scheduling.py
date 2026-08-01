from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from bot.scheduling import ActiveWindow, due_nudges, plan_announcement, plan_nudges

IST = ZoneInfo("Asia/Kolkata")
WINDOW = ActiveWindow(start=time(7, 0), end=time(1, 0))  # 07:00 -> 01:00, wraps


def ist(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 8, day, hour, minute, tzinfo=IST)


class TestActiveWindow:
    @pytest.mark.parametrize(
        "moment,expected",
        [
            (ist(10, 7, 0), True),  # opening edge is active
            (ist(10, 15), True),
            (ist(10, 23), True),
            (ist(10, 0, 30), True),  # after midnight, still inside the window
            (ist(10, 1, 0), False),  # closing edge is quiet
            (ist(10, 4), False),
            (ist(10, 6, 59), False),
        ],
    )
    def test_contains_handles_midnight_wrap(self, moment, expected):
        assert WINDOW.contains(moment) is expected

    def test_non_wrapping_window(self):
        window = ActiveWindow(start=time(9, 0), end=time(22, 0))
        assert window.contains(ist(10, 12)) is True
        assert window.contains(ist(10, 23)) is False
        assert window.contains(ist(10, 3)) is False

    def test_next_active_defers_out_of_quiet_hours(self):
        assert WINDOW.next_active(ist(10, 3)) == ist(10, 7)

    def test_next_active_is_identity_inside_window(self):
        assert WINDOW.next_active(ist(10, 15)) == ist(10, 15)

    def test_next_active_rolls_to_tomorrow_for_non_wrapping_window(self):
        window = ActiveWindow(start=time(9, 0), end=time(22, 0))
        assert window.next_active(ist(10, 23)) == ist(11, 9)

    def test_last_active_before_pulls_back_to_window_close(self):
        assert WINDOW.last_active_before(ist(10, 3)) == ist(10, 0, 59)

    def test_last_active_before_is_identity_inside_window(self):
        assert WINDOW.last_active_before(ist(10, 15)) == ist(10, 15)

    def test_last_active_before_rolls_back_a_day_when_needed(self):
        window = ActiveWindow(start=time(9, 0), end=time(22, 0))
        assert window.last_active_before(ist(10, 7)) == ist(9, 21, 59)


class TestPlanNudges:
    def test_daytime_deadline_keeps_offsets_unchanged(self):
        deadline = ist(12, 17)
        nudges = plan_nudges(deadline, [48, 24, 6, 2], WINDOW, now=ist(10, 9))
        assert [n.fire_at for n in nudges] == [
            ist(10, 17),  # T-48h
            ist(11, 17),  # T-24h
            ist(12, 11),  # T-6h
            ist(12, 15),  # T-2h
        ]

    def test_nudges_never_land_after_the_deadline(self):
        deadline = ist(12, 3)  # deadline inside quiet hours
        nudges = plan_nudges(deadline, [48, 24, 6, 2], WINDOW, now=ist(10, 9))
        assert nudges, "expected at least one reminder"
        assert all(n.fire_at < deadline for n in nudges)

    def test_quiet_hour_deadline_pulls_final_nudge_before_midnight(self):
        # A 03:00 deadline must be nudged at 00:59, not deferred to 07:00 --
        # by 07:00 the deadline is four hours gone.
        deadline = ist(12, 3)
        nudges = plan_nudges(deadline, [6, 2], WINDOW, now=ist(10, 9))
        assert nudges[-1].fire_at == ist(12, 0, 59)

    def test_collapsing_offsets_are_deduplicated(self):
        # A 06:00 deadline puts both T-4h (02:00) and T-2h (04:00) in quiet
        # hours, so both clamp to the same 00:59 and must merge into one ping.
        deadline = ist(12, 6)
        nudges = plan_nudges(deadline, [4, 2], WINDOW, now=ist(10, 9))
        assert len(nudges) == 1
        assert nudges[0].fire_at == ist(12, 0, 59)

    def test_offsets_spanning_quiet_hours_stay_separate(self):
        # T-6h lands at 22:00, which is active, so it must not be pulled back
        # and merged with the T-2h reminder at 00:59.
        deadline = ist(12, 4)
        nudges = plan_nudges(deadline, [6, 2], WINDOW, now=ist(10, 9))
        assert [n.fire_at for n in nudges] == [ist(11, 22), ist(12, 0, 59)]

    def test_past_offsets_are_dropped_not_fired_late(self):
        # T-6h would have been 11:00, already an hour gone -- it is dropped
        # rather than fired late alongside the T-2h reminder.
        deadline = ist(11, 17)
        nudges = plan_nudges(deadline, [48, 24, 6, 2], WINDOW, now=ist(11, 12))
        assert [n.offset_hours for n in nudges] == [2]
        assert nudges[0].fire_at == ist(11, 15)

    def test_deadline_already_passed_yields_nothing(self):
        assert plan_nudges(ist(10, 9), [24, 2], WINDOW, now=ist(11, 12)) == []

    def test_nudge_keys_are_distinct_and_stable(self):
        nudges = plan_nudges(ist(12, 17), [48, 24, 6, 2], WINDOW, now=ist(10, 9))
        keys = [n.key for n in nudges]
        assert keys == ["nudge:48h", "nudge:24h", "nudge:6h", "nudge:2h"]
        assert len(set(keys)) == len(keys)


class TestDueNudges:
    """The dispatcher asks "what should I send now?", which is the opposite
    question to "what should I schedule?" -- these guard the difference."""

    def test_nothing_is_due_before_its_moment(self):
        deadline = ist(12, 17)
        assert due_nudges(deadline, [48, 24, 6, 2], WINDOW, anchor=ist(10, 9), now=ist(10, 9)) == []

    def test_a_reminder_becomes_due_once_its_moment_passes(self):
        deadline = ist(12, 17)
        anchor = ist(10, 9)
        due = due_nudges(deadline, [48, 24, 6, 2], WINDOW, anchor=anchor, now=ist(10, 17))
        assert [n.offset_hours for n in due] == [48]

    def test_due_list_accumulates_as_the_deadline_approaches(self):
        deadline = ist(12, 17)
        anchor = ist(10, 9)
        # 12:00 on the day: the 11:00 reminder has passed, the 15:00 one has not.
        due = due_nudges(deadline, [48, 24, 6, 2], WINDOW, anchor=anchor, now=ist(12, 12))
        assert [n.offset_hours for n in due] == [48, 24, 6]

    def test_schedule_does_not_shift_when_the_anchor_is_held_fixed(self):
        # Same anchor, later now: earlier entries must be identical, which is
        # what makes de-duplication by key correct across restarts.
        deadline = ist(12, 17)
        anchor = ist(10, 9)
        early = due_nudges(deadline, [48, 24, 6, 2], WINDOW, anchor=anchor, now=ist(11, 18))
        later = due_nudges(deadline, [48, 24, 6, 2], WINDOW, anchor=anchor, now=ist(12, 16))
        assert later[: len(early)] == early

    def test_a_job_discovered_late_skips_offsets_it_missed(self):
        # Found 3h before closing: the 48h and 24h reminders are gone for good,
        # not fired in a burst.
        deadline = ist(12, 17)
        due = due_nudges(deadline, [48, 24, 6, 2], WINDOW, anchor=ist(12, 14), now=ist(12, 16))
        assert [n.offset_hours for n in due] == [2]


class TestPlanAnnouncement:
    def test_quiet_hour_discovery_waits_for_morning(self):
        assert plan_announcement(ist(10, 4), ist(20, 17), WINDOW) == ist(10, 7)

    def test_active_hour_discovery_is_immediate(self):
        assert plan_announcement(ist(10, 15), ist(20, 17), WINDOW) == ist(10, 15)

    def test_imminent_deadline_overrides_quiet_hours(self):
        # Found at 04:00, closes at 06:00 -- waiting until 07:00 would miss it.
        assert plan_announcement(ist(10, 4), ist(10, 6), WINDOW) == ist(10, 4)

    def test_missing_deadline_still_respects_quiet_hours(self):
        assert plan_announcement(ist(10, 4), None, WINDOW) == ist(10, 7)


def test_full_lifecycle_never_alerts_during_quiet_hours_or_too_late():
    """Property check across many deadlines: nothing fires in quiet hours
    unless it is the last chance before a quiet-hour deadline."""
    now = ist(10, 8)
    for hours_ahead in range(3, 240, 3):
        deadline = now + timedelta(hours=hours_ahead)
        for nudge in plan_nudges(deadline, [48, 24, 6, 2], WINDOW, now=now):
            assert now < nudge.fire_at < deadline
            if not WINDOW.contains(nudge.fire_at):
                pytest.fail(f"nudge at {nudge.fire_at} is inside quiet hours")


class TestDenseOffsetLadder:
    """A user who wants maximum reminders needs offsets that actually survive
    the 90-minute merge and the quiet-hours clamp, rather than silently
    collapsing into each other."""

    LADDER = [72, 48, 24, 12, 6, 3, 1]

    def test_daytime_deadline_keeps_every_offset(self):
        nudges = plan_nudges(ist(20, 17), self.LADDER, WINDOW, now=ist(10, 9))
        assert len(nudges) == len(self.LADDER)

    def test_morning_deadline_merges_only_the_overnight_pair(self):
        # T-6h (03:00) and T-3h (06:00) both clamp back to 00:59 and merge.
        nudges = plan_nudges(ist(20, 9), self.LADDER, WINDOW, now=ist(10, 9))
        assert len(nudges) == len(self.LADDER) - 1

    def test_every_reminder_lands_in_active_hours_and_before_the_deadline(self):
        for hour in range(0, 24):
            deadline = ist(20, hour) if hour else ist(20, 0)
            for nudge in plan_nudges(deadline, self.LADDER, WINDOW, now=ist(10, 9)):
                assert WINDOW.contains(nudge.fire_at)
                assert nudge.fire_at < deadline

    def test_reminders_stay_at_least_the_merge_gap_apart(self):
        from bot.scheduling import MIN_GAP_BETWEEN_NUDGES

        for hour in range(0, 24):
            nudges = plan_nudges(ist(20, hour), self.LADDER, WINDOW, now=ist(10, 9))
            gaps = [
                nudges[i + 1].fire_at - nudges[i].fire_at for i in range(len(nudges) - 1)
            ]
            assert all(gap >= MIN_GAP_BETWEEN_NUDGES for gap in gaps)
