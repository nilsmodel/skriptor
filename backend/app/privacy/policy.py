"""Retention policy: the mode, the periods and the rules that keep them consistent.

Pure logic on purpose (no database access, no ``app.config`` import): the
settings validation, the runtime-settings loader, the admin API and the tests
share it.

Modes, from low to high:

- ``off``: no time-based step runs.
- ``dry_run`` (UI: "Vorschau", env alias ``preview``): every time-based step
  only counts what it would delete. This is the default: an unset
  ``RETENTION_MODE`` never deletes anything.
- ``on``: the time-based steps delete.

The mode governs only the time-based steps (periods below). Explicit erasures
(an admin or a user deletes an account or a job) and the cleanup of stored
objects that no job or account references any more are not time-based and must
run in every mode.

Where the configured policy comes from (``resolve``):

- normally the ``runtime_settings`` row, which admins edit at runtime; the
  environment (``RETENTION_*``) only seeds it once;
- with ``RETENTION_LOCKED=true`` the environment, and the admin API is
  read-only.

Upgrade safety: a row seeded on an installation that already has accounts gets
mode ``dry_run`` at most and ``preview_required``. While that flag is set the
effective mode is capped at ``dry_run``, also when the policy comes from the
environment (``RETENTION_LOCKED=true`` with ``RETENTION_MODE=on``). Only an
admin's explicit activation clears it. Resetting the row to the environment
values never switches deletion on either (``reset_to_env``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

RetentionMode = Literal["off", "dry_run", "on"]

# Ordered from "nothing runs" to "deletes".
MODES: tuple[RetentionMode, ...] = ("off", "dry_run", "on")
# The mode of an unset RETENTION_MODE: count only, never delete.
DEFAULT_ENV_MODE: RetentionMode = "dry_run"
_MODE_ALIASES = {"preview": "dry_run", "dry-run": "dry_run"}

MAX_DAYS = 3650
MIN_INACTIVE_ACCOUNT_DAYS = 30

# The bucket lifecycle (ILM) is only a backstop behind the app's own deletion:
# each rule expires objects this many days after the configured period, so the
# app always deletes first and the source media of a job that waits in a long
# queue is not expired by the uploads rule.
LIFECYCLE_GRACE_DAYS = 7

# Policy field -> environment variable. The Settings attribute and the
# runtime_settings column are both named "retention_<field>".
ENV_NAMES: dict[str, str] = {
    "mode": "RETENTION_MODE",
    "media_delete_on_completion": "RETENTION_MEDIA_DELETE_ON_COMPLETION",
    "media_max_days": "RETENTION_MEDIA_MAX_DAYS",
    "transcript_days": "RETENTION_TRANSCRIPT_DAYS",
    "job_days": "RETENTION_JOB_DAYS",
    "failed_job_days": "RETENTION_FAILED_JOB_DAYS",
    "audit_days": "RETENTION_AUDIT_DAYS",
    "audit_network_days": "RETENTION_AUDIT_NETWORK_DAYS",
    "inactive_account_days": "RETENTION_INACTIVE_ACCOUNT_DAYS",
}
_DAY_FIELDS = (
    "media_max_days",
    "transcript_days",
    "job_days",
    "failed_job_days",
    "audit_days",
    "audit_network_days",
    "inactive_account_days",
)
_PREFIX = "retention_"

_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "canceled"})


def normalize_mode(value: object) -> RetentionMode | None:
    """The canonical mode of an environment value; None when unset or empty."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    text = _MODE_ALIASES.get(text, text)
    if text not in MODES:
        raise ValueError(f"unknown retention mode {value!r} (use off, dry_run/preview or on)")
    return text  # type: ignore[return-value]


def mode_level(mode: str) -> int:
    return MODES.index(mode)  # type: ignore[arg-type]


def lower_mode(a: RetentionMode, b: RetentionMode) -> RetentionMode:
    return a if mode_level(a) <= mode_level(b) else b


@dataclass(frozen=True)
class Violation:
    code: str  # stable, for clients
    fields: tuple[str, ...]  # policy fields involved
    message: str  # German, shown in the admin UI


def rule_violations(values: Mapping[str, Any]) -> list[Violation]:
    """Every broken rule of a policy given as {field: value} (the mode is ignored)."""
    problems: list[Violation] = []
    for name in _DAY_FIELDS:
        days = values[name]
        if not 0 <= days <= MAX_DAYS:
            problems.append(
                Violation(
                    "retention_days_out_of_range",
                    (name,),
                    f"Alle Fristen liegen zwischen 0 (unbegrenzt) und {MAX_DAYS} Tagen.",
                )
            )
    if problems:
        return problems
    transcripts, jobs = values["transcript_days"], values["job_days"]
    audit, network = values["audit_days"], values["audit_network_days"]
    inactive = values["inactive_account_days"]
    if transcripts == 0 and jobs > 0:
        # Deleting a job deletes its transcripts with it.
        problems.append(
            Violation(
                "retention_jobs_outlive_unlimited_transcripts",
                ("job_days", "transcript_days"),
                "Solange Transkripte unbegrenzt aufbewahrt werden, müssen auch erfolgreich "
                "abgeschlossene Aufträge unbegrenzt bleiben: Mit dem Auftrag werden seine "
                "Transkripte gelöscht.",
            )
        )
    elif jobs > 0 and jobs < transcripts:
        problems.append(
            Violation(
                "retention_jobs_shorter_than_transcripts",
                ("job_days", "transcript_days"),
                "Erfolgreich abgeschlossene Aufträge müssen mindestens so lange aufbewahrt "
                "werden wie ihre Transkripte: Mit dem Auftrag werden seine Transkripte gelöscht.",
            )
        )
    if audit > 0 and network > audit:
        problems.append(
            Violation(
                "retention_network_longer_than_audit",
                ("audit_network_days", "audit_days"),
                "IP-Adressen und User-Agents können nicht länger aufbewahrt werden als das "
                "Audit-Protokoll selbst.",
            )
        )
    if 0 < inactive < MIN_INACTIVE_ACCOUNT_DAYS:
        problems.append(
            Violation(
                "retention_inactive_accounts_too_short",
                ("inactive_account_days",),
                f"Inaktive Konten werden frühestens nach {MIN_INACTIVE_ACCOUNT_DAYS} Tagen "
                "gelöscht (0 = nie).",
            )
        )
    return problems


_Days = Annotated[int, Field(ge=0, le=MAX_DAYS)]


class RetentionPolicy(BaseModel):
    """A complete retention policy. Days count from the event named in the docs;
    0 keeps the data without a time limit."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: RetentionMode
    # Delete a job's source media once the job is finished (succeeded, failed, canceled).
    media_delete_on_completion: bool
    # Upper bound for source media, from the upload.
    media_max_days: _Days
    # Transcripts of succeeded jobs, from the job's end.
    transcript_days: _Days
    # The entry of a succeeded job (filename, parameters, times), from the job's end.
    job_days: _Days
    # Failed and canceled jobs, from the job's end.
    failed_job_days: _Days
    # Audit log rows, from the event.
    audit_days: _Days
    # IP address, user agent and request id in audit rows, from the event.
    audit_network_days: _Days
    # Accounts without a login for this long (never admins); 0 = never.
    inactive_account_days: _Days

    @model_validator(mode="after")
    def _consistent(self) -> RetentionPolicy:
        problems = rule_violations(self.model_dump())
        if problems:
            first = problems[0]
            raise PydanticCustomError(first.code, first.message)
        return self


POLICY_FIELDS: tuple[str, ...] = tuple(RetentionPolicy.model_fields)


def to_columns(p: RetentionPolicy) -> dict[str, Any]:
    """The policy as runtime_settings column values."""
    return {_PREFIX + name: value for name, value in p.model_dump().items()}


def from_columns(obj: Any) -> dict[str, Any]:
    """The policy fields of a runtime_settings row (or anything with retention_* attributes)."""
    return {name: getattr(obj, _PREFIX + name) for name in POLICY_FIELDS}


def env_values(s: Any) -> dict[str, Any]:
    """The policy the environment describes, as {field: value} (``s``: app Settings)."""
    values = from_columns(s)
    values["mode"] = values["mode"] or DEFAULT_ENV_MODE
    return values


def env_policy(s: Any) -> RetentionPolicy:
    return RetentionPolicy(**env_values(s))


def seed_mode(env_mode: RetentionMode, *, has_accounts: bool) -> tuple[RetentionMode, bool]:
    """(stored mode, preview_required) for a newly seeded runtime_settings row.

    An installation that already has accounts (an upgrade) starts in dry_run at
    most, and nothing is deleted before an admin activates retention."""
    if has_accounts:
        return lower_mode(env_mode, "dry_run"), True
    return env_mode, False


@dataclass(frozen=True)
class EffectiveRetention:
    # The configured policy: the environment when locked, else the stored row.
    policy: RetentionPolicy
    # What actually runs: the policy's mode, capped at dry_run while the upgrade
    # preview has not been confirmed by an admin.
    mode: RetentionMode
    locked: bool
    preview_required: bool

    @property
    def deletes(self) -> bool:
        """Time-based steps delete."""
        return self.mode == "on"

    @property
    def counts_only(self) -> bool:
        """Time-based steps only count."""
        return self.mode == "dry_run"


def resolve(
    *,
    stored: RetentionPolicy,
    env: RetentionPolicy,
    locked: bool,
    preview_required: bool,
) -> EffectiveRetention:
    configured = env if locked else stored
    mode = configured.mode
    if preview_required:
        mode = lower_mode(mode, "dry_run")
    return EffectiveRetention(
        policy=configured, mode=mode, locked=locked, preview_required=preview_required
    )


def reset_to_env(current: RetentionPolicy, env: RetentionPolicy) -> RetentionPolicy:
    """The environment values for the stored row, without switching deletion on:
    from a lower mode, an environment mode of "on" becomes "dry_run" (the admin
    activates deletion explicitly, after the preview)."""
    mode = env.mode
    if mode == "on" and current.mode != "on":
        mode = "dry_run"
    return env.model_copy(update={"mode": mode})


def changes(old: Mapping[str, Any], new: RetentionPolicy) -> dict[str, list[Any]]:
    """{field: [old, new]} for every field that differs (values only, no personal data)."""
    return {
        name: [old[name], value] for name, value in new.model_dump().items() if old[name] != value
    }


def expiry_dates(
    eff: EffectiveRetention,
    *,
    status: object,
    finished_at: datetime | None,
    updated_at: datetime,
) -> tuple[datetime | None, datetime | None]:
    """(results deleted from, entry deleted from) for one job.

    Lower bounds: the deletion happens at the first retention run after them.
    None where nothing is scheduled: the mode is not "on", the period is 0, or
    the job is still in progress. Jobs canceled before they started may lack
    ``finished_at``; their last update counts instead."""
    status = getattr(status, "value", status)
    if not eff.deletes or status not in _TERMINAL_STATUSES:
        return None, None
    ref = finished_at or updated_at
    p = eff.policy

    def _after(days: int) -> datetime | None:
        return ref + timedelta(days=days) if days else None

    if status == "succeeded":
        return _after(p.transcript_days), _after(p.job_days)
    return None, _after(p.failed_job_days)


def job_dates(
    eff: EffectiveRetention,
    *,
    status: object,
    finished_at: datetime | None,
    updated_at: datetime,
    artifacts_purged_at: datetime | None,
) -> tuple[datetime | None, datetime | None]:
    """``expiry_dates`` as a job's owner sees them: no results date once retention
    already deleted the results."""
    results, entry = expiry_dates(
        eff, status=status, finished_at=finished_at, updated_at=updated_at
    )
    if artifacts_purged_at is not None:
        results = None
    return results, entry


def inactive_deletion_date(
    eff: EffectiveRetention,
    *,
    last_activity_at: datetime | None,
    is_admin: bool,
    disabled: bool,
    deletion_pending: bool,
) -> datetime | None:
    """From when an account without a sign-in is erased (a lower bound, like
    ``expiry_dates``). None when nothing is scheduled: the mode is not "on", the
    period is 0, or retention never selects the account (admins, disabled accounts,
    accounts already being erased; same rule as app/privacy/retention.py). A
    sign-in moves the date."""
    days = eff.policy.inactive_account_days
    if not eff.deletes or not days or last_activity_at is None:
        return None
    if is_admin or disabled or deletion_pending:
        return None
    return last_activity_at + timedelta(days=days)


def lifecycle_days(p: RetentionPolicy, *, upload_min_days: int = 0) -> dict[str, int | None]:
    """Expiry days of the bucket lifecycle backstop per area (None = no rule).

    The uploads rule never expires an object before ``upload_min_days``: the
    longest a job can stay unfinished (app/privacy/retention.py), so the
    lifecycle never deletes the source media of a job that is not finished."""
    uploads = None
    if p.media_max_days:
        uploads = max(p.media_max_days + LIFECYCLE_GRACE_DAYS, upload_min_days)
    return {
        "uploads": uploads,
        "transcripts": p.transcript_days + LIFECYCLE_GRACE_DAYS if p.transcript_days else None,
    }
