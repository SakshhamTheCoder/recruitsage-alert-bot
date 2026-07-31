"""Rendering and button-wiring tests.

The important one here is the custom_id round-trip: buttons are revived after a
restart by matching their custom_id against a regex template. If the two ever
drift apart, every button posted before the restart silently stops responding,
and nothing else in the system would notice.
"""

from datetime import datetime, timedelta, timezone

import pytest

from bot.portal.models import Job
from bot.ui.embeds import footer_text, job_embed, nudge_text
from bot.ui.views import _StatusButton, job_view


def make_job(**overrides) -> Job:
    defaults = dict(
        id="0f9c1e2a-4b7d-4a1e-9c33-77aa10bb22cc",
        title="Software Engineer",
        company="Acme",
        location="Bengaluru",
        job_type="Full Time",
        deadline=datetime(2026, 8, 12, 17, tzinfo=timezone.utc),
        eligible_batches=["2027"],
        salary_note="18 LPA",
    )
    defaults.update(overrides)
    return Job(**defaults)


class TestCustomIdRoundTrip:
    def test_generated_ids_match_the_revival_template(self):
        job = make_job()
        for item in job_view(job).children:
            match = _StatusButton.__discord_ui_compiled_template__.match(item.custom_id)
            assert match is not None, f"{item.custom_id!r} would not survive a restart"
            assert match["job_id"] == job.id

    def test_both_actions_are_present_and_distinct(self):
        buttons = job_view(make_job()).children
        assert len(buttons) == 2
        statuses = {
            _StatusButton.__discord_ui_compiled_template__.match(b.custom_id)["status"]
            for b in buttons
        }
        assert statuses == {"applied", "skipped"}

    def test_custom_ids_stay_within_discord_limit(self):
        # Discord rejects custom_ids over 100 characters.
        for item in job_view(make_job()).children:
            assert len(item.custom_id) <= 100


class TestJobEmbed:
    def test_shows_company_title_and_deadline(self):
        embed = job_embed(make_job())
        assert embed.title == "Software Engineer"
        assert embed.author.name == "Acme"
        deadline_field = next(f for f in embed.fields if f.name == "Deadline")
        # Rendered as a Discord timestamp so it counts down per viewer.
        assert "<t:" in deadline_field.value

    def test_missing_deadline_is_stated_not_hidden(self):
        embed = job_embed(make_job(deadline=None))
        deadline_field = next(f for f in embed.fields if f.name == "Deadline")
        assert "Not listed" in deadline_field.value

    def test_unverified_batch_is_flagged(self):
        embed = job_embed(make_job(eligible_batches=[], batch_unverified=True))
        batch_field = next(f for f in embed.fields if f.name == "Batch")
        assert "Verify" in batch_field.value

    def test_closing_soon_changes_colour(self):
        soon = datetime.now(timezone.utc) + timedelta(hours=2)
        later = datetime.now(timezone.utc) + timedelta(days=5)
        assert job_embed(make_job(deadline=soon)).colour != job_embed(
            make_job(deadline=later)
        ).colour

    def test_optional_fields_are_omitted_when_absent(self):
        embed = job_embed(make_job(location=None, job_type=None, salary_note=None))
        names = {f.name for f in embed.fields}
        assert "Location" not in names
        assert "Package" not in names


class TestFooter:
    def test_prompts_when_nobody_has_responded(self):
        assert "Mark applied" in footer_text(0, 0)

    @pytest.mark.parametrize(
        "applied,skipped,expected",
        [(2, 0, "2 applied"), (0, 3, "3 skipped"), (2, 3, "2 applied · 3 skipped")],
    )
    def test_tallies_are_summarised(self, applied, skipped, expected):
        assert footer_text(applied, skipped) == expected


class TestNudgeText:
    def test_mentions_everyone_passed_in(self):
        text = nudge_text(make_job(), ["<@1>", "<@2>"])
        assert "<@1>" in text and "<@2>" in text
        assert "Acme" in text

    def test_handles_a_posting_with_no_deadline(self):
        assert "closing soon" in nudge_text(make_job(deadline=None), ["<@1>"])
