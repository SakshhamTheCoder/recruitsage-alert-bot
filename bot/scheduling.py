"""Decides *when* to alert, given a deadline and the hours you can actually apply.

Two rules drive everything here:

1. A reminder about a deadline must never be pushed *later*, because a reminder
   that arrives after the deadline is worse than useless. If the natural time
   lands in quiet hours, it moves earlier.
2. A "new job posted" announcement has no urgency, so it moves *later* out of
   quiet hours -- unless the deadline itself falls inside them, in which case
   waiting would mean missing it entirely.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

# Two nudges landing minutes apart is noise, not urgency. When clamping
# collapses several offsets into the same corner of the day, keep one.
MIN_GAP_BETWEEN_NUDGES = timedelta(minutes=90)


@dataclass(frozen=True)
class ActiveWindow:
    """The hours you can realistically open the portal and apply.

    The window may wrap past midnight (07:00 -> 01:00), which is the normal
    case for a student schedule, so every check handles wrapping explicitly.
    """

    start: time
    end: time

    @property
    def wraps_midnight(self) -> bool:
        return self.start > self.end

    def contains(self, moment: datetime) -> bool:
        clock = moment.timetz().replace(tzinfo=None)
        if self.wraps_midnight:
            return clock >= self.start or clock < self.end
        return self.start <= clock < self.end

    def next_active(self, moment: datetime) -> datetime:
        """The first active instant at or after `moment`."""
        if self.contains(moment):
            return moment
        opening = moment.replace(
            hour=self.start.hour, minute=self.start.minute, second=0, microsecond=0
        )
        if opening < moment:
            opening += timedelta(days=1)
        return opening

    def last_active_before(self, moment: datetime) -> datetime:
        """The last active instant at or before `moment`."""
        if self.contains(moment):
            return moment
        closing = moment.replace(
            hour=self.end.hour, minute=self.end.minute, second=0, microsecond=0
        ) - timedelta(minutes=1)
        if closing > moment:
            closing -= timedelta(days=1)
        return closing


@dataclass(frozen=True)
class Nudge:
    """A planned reminder. `offset_hours` is how far before the deadline it was
    aimed; `fire_at` is where it landed after clamping into active hours."""

    offset_hours: float
    fire_at: datetime

    @property
    def key(self) -> str:
        """Stable identifier so a nudge is sent at most once per job."""
        return f"nudge:{self.offset_hours:g}h"


def plan_nudges(
    deadline: datetime,
    offsets_hours: list[float],
    window: ActiveWindow,
    now: datetime,
) -> list[Nudge]:
    """Reminder times for one job, clamped into hours you can act on.

    Offsets whose slot has already passed are dropped rather than fired late.
    """
    planned: list[Nudge] = []
    for offset in offsets_hours:
        target = deadline - timedelta(hours=offset)
        fire_at = window.last_active_before(target)
        # Only keep reminders that are still ahead of us and still ahead of the
        # deadline. Clamping backwards can never overshoot the deadline, but the
        # raw offset can already be in the past.
        if fire_at <= now or fire_at >= deadline:
            continue
        planned.append(Nudge(offset_hours=offset, fire_at=fire_at))

    kept: list[Nudge] = []
    for nudge in sorted(planned, key=lambda n: n.fire_at):
        if kept and nudge.fire_at - kept[-1].fire_at < MIN_GAP_BETWEEN_NUDGES:
            kept[-1] = nudge  # keep the one closest to the deadline
        else:
            kept.append(nudge)
    return kept


def due_nudges(
    deadline: datetime,
    offsets_hours: list[float],
    window: ActiveWindow,
    anchor: datetime,
    now: datetime,
) -> list[Nudge]:
    """Reminders whose moment has arrived.

    The schedule is fixed at `anchor` -- when the posting was first seen -- not
    at `now`. Planning from `now` on every tick would mean no reminder is ever
    due, because planning only ever looks forward.
    """
    return [
        nudge
        for nudge in plan_nudges(deadline, offsets_hours, window, anchor)
        if nudge.fire_at <= now
    ]


def plan_announcement(
    discovered_at: datetime, deadline: datetime | None, window: ActiveWindow
) -> datetime:
    """When to announce a newly discovered job.

    Held until active hours so a 04:00 scrape does not wake anyone, unless the
    deadline would pass during the wait.
    """
    moment = window.next_active(discovered_at)
    if deadline is not None and moment >= deadline:
        return discovered_at
    return moment
