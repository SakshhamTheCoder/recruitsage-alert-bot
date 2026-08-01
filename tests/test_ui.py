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


def _status_buttons(view):
    """The clickable status buttons, excluding the link button, which carries
    a URL instead of a custom_id."""
    return [item for item in view.children if getattr(item, "custom_id", None)]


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
        for item in _status_buttons(job_view(job)):
            match = _StatusButton.__discord_ui_compiled_template__.match(item.custom_id)
            assert match is not None, f"{item.custom_id!r} would not survive a restart"
            assert match["job_id"] == job.id

    def test_both_actions_are_present_and_distinct(self):
        buttons = _status_buttons(job_view(make_job()))
        assert len(buttons) == 2
        statuses = {
            _StatusButton.__discord_ui_compiled_template__.match(b.custom_id)["status"]
            for b in buttons
        }
        assert statuses == {"applied", "skipped"}

    def test_custom_ids_stay_within_discord_limit(self):
        # Discord rejects custom_ids over 100 characters.
        for item in _status_buttons(job_view(make_job())):
            assert len(item.custom_id) <= 100


class TestJobEmbed:
    def test_shows_company_title_and_deadline(self):
        embed = job_embed(make_job())
        assert embed.title == "Software Engineer"
        assert embed.author.name == "Acme"
        deadline_field = next(f for f in embed.fields if f.name == "Closes")
        # Rendered as a Discord timestamp so it counts down per viewer.
        assert "<t:" in deadline_field.value

    def test_missing_deadline_is_stated_not_hidden(self):
        embed = job_embed(make_job(deadline=None))
        deadline_field = next(f for f in embed.fields if f.name == "Closes")
        assert "Not stated" in deadline_field.value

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


class TestRicherFields:
    """Fields added from data the portal already returned but we discarded."""

    def test_company_logo_becomes_the_thumbnail(self):
        embed = job_embed(make_job(logo_url="https://cdn.example/acme.png"))
        assert embed.thumbnail.url == "https://cdn.example/acme.png"

    def test_no_thumbnail_when_there_is_no_logo(self):
        assert job_embed(make_job(logo_url=None)).thumbnail.url is None

    def test_the_cgpa_cutoff_is_shown(self):
        embed = job_embed(make_job(cgpa_cutoff="6.5", allows_backlogs=False))
        field = next(f for f in embed.fields if f.name == "Eligibility")
        # Almost every posting disallows backlogs, so saying so each time is
        # noise that crowds out the cutoff.
        assert field.value == "CGPA 6.5+"

    def test_backlogs_allowed_is_stated_because_it_is_the_exception(self):
        embed = job_embed(make_job(cgpa_cutoff="7", allows_backlogs=True))
        field = next(f for f in embed.fields if f.name == "Eligibility")
        assert "backlogs allowed" in field.value

    def test_eligibility_is_omitted_when_nothing_is_known(self):
        embed = job_embed(make_job(cgpa_cutoff=None, allows_backlogs=None))
        assert "Eligibility" not in {f.name for f in embed.fields}

    def test_long_selection_process_is_truncated(self):
        embed = job_embed(make_job(selection_process="Round. " * 100))
        field = next(f for f in embed.fields if f.name == "Process")
        assert len(field.value) <= 180
        assert field.value.endswith("…")

    def test_urgency_escalates_through_three_colours(self):
        from bot.ui.embeds import CLOSING, NEUTRAL, URGENT

        now = datetime.now(timezone.utc)
        assert job_embed(make_job(deadline=now + timedelta(hours=2))).colour == URGENT
        assert job_embed(make_job(deadline=now + timedelta(hours=12))).colour == CLOSING
        assert job_embed(make_job(deadline=now + timedelta(days=5))).colour == NEUTRAL


class TestLinkButton:
    def test_a_link_to_the_posting_is_offered(self):
        links = [i for i in job_view(make_job()).children if getattr(i, "url", None)]
        assert len(links) == 1
        assert links[0].url.endswith("0f9c1e2a-4b7d-4a1e-9c33-77aa10bb22cc")

    def test_a_jd_link_appears_when_the_posting_has_one(self):
        view = job_view(make_job(jd_url="https://cdn/jd.pdf"))
        labels = {i.label for i in view.children if getattr(i, "url", None)}
        assert labels == {"Open posting", "Job description"}

    def test_no_jd_button_without_a_usable_url(self):
        view = job_view(make_job(jd_url=None))
        labels = {i.label for i in view.children if getattr(i, "url", None)}
        assert labels == {"Open posting"}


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

    def test_the_final_hours_are_called_out(self):
        soon = datetime.now(timezone.utc) + timedelta(hours=2)
        assert "Last chance" in nudge_text(make_job(deadline=soon), ["<@1>"])

    def test_earlier_reminders_are_not_alarmist(self):
        later = datetime.now(timezone.utc) + timedelta(days=2)
        assert "Last chance" not in nudge_text(make_job(deadline=later), ["<@1>"])


class TestApplyLink:
    def test_company_apply_link_is_offered_when_present(self):
        view = job_view(make_job(apply_url="https://careers.acme.com/123"))
        labels = [i.label for i in view.children if getattr(i, "url", None)]
        assert labels == ["Open posting", "Apply on company site"]

    def test_absent_when_the_posting_has_none(self):
        view = job_view(make_job(apply_url=None))
        labels = [i.label for i in view.children if getattr(i, "url", None)]
        assert labels == ["Open posting"]

    def test_buttons_stay_within_one_action_row(self):
        # Discord allows five components per row; exceeding it is a hard error.
        view = job_view(
            make_job(apply_url="https://careers.acme.com/1", jd_url="https://cdn/jd.pdf")
        )
        assert len(view.children) <= 5


class TestNudgeAcrossChannels:
    """When reminders live in their own channel, a reply cannot reach the
    announcement, so the reminder carries a link to it instead."""

    def test_a_link_is_included_when_given(self):
        text = nudge_text(make_job(), ["<@1>"], "https://discord.com/channels/1/2/3")
        assert "[Original posting](https://discord.com/channels/1/2/3)" in text

    def test_no_link_when_replying_in_the_same_channel(self):
        assert "Original posting" not in nudge_text(make_job(), ["<@1>"])

    def test_the_mention_still_leads(self):
        text = nudge_text(make_job(), ["<@1>"], "https://discord.com/channels/1/2/3")
        assert text.startswith("<@1>")
