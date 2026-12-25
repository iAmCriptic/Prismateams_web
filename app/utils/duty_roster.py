"""Helpers for Dienstplan: permissions, month bootstrap, hours & overtime."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from typing import Iterable

import json
import logging
import re

from app import db
from sqlalchemy import inspect, text

from app.models.duty_roster import (
    MONTH_NAMES_DE,
    WEEKDAY_NAMES_DE,
    DutyExternalPerson,
    DutyPersonConfig,
    DutyPersonOvertimeYear,
    DutyPersonSollHistory,
    DutyPersonVacationYear,
    DutyTeamVacationYear,
    DutyPrivatePreference,
    DutyRoster,
    DutyRosterColumn,
    DutyRosterDay,
    DutyRosterEntry,
    DutyRosterPlanner,
    DutyTimeEntry,
    ENTRY_TYPE_HOLIDAY,
    ENTRY_TYPE_OVERTIME_REDUCTION,
    ENTRY_TYPE_SHIFT,
    ENTRY_TYPE_SICK,
    ENTRY_TYPE_VACATION,
    TIME_ENTRY_HOLIDAY,
    TIME_ENTRY_SICK,
    TIME_ENTRY_VACATION,
    TIME_ENTRY_WORK,
)
from app.models.team import Team, TeamMember
from app.utils.multi_mailboxes import can_manage_team
from app.utils.team_module_settings import is_team_section_enabled
from app.utils.user_content_access import user_may_access_public

# Alternating KW background colors (Excel-Screenshot: Rosa / Hellblau / …)
KW_COLORS = ('#f4c2c8', '#b8d4f0', '#ffe0b2', '#d4c4f0', '#c8e6c9')

logger = logging.getLogger(__name__)
_duty_schema_ready = False


def ensure_duty_schema() -> bool:
    """Neue Tabellen/Spalten für bestehende DBs nachziehen.

    Returns True wenn Schema nutzbar ist. Fehler werden geloggt (kein stilles pass).
    """
    global _duty_schema_ready
    if _duty_schema_ready:
        return True

    try:
        db.create_all()
    except Exception:
        logger.exception('duty_roster: db.create_all() fehlgeschlagen')
        return False

    try:
        insp = inspect(db.engine)
        table_names = set(insp.get_table_names())
        if 'duty_person_configs' not in table_names:
            # create_all hätte die Tabelle anlegen sollen — ohne sie kein Dienstplan
            logger.error(
                'duty_roster: Tabelle duty_person_configs fehlt nach create_all'
            )
            return False

        alters: list[str] = []
        cols = {c['name'] for c in insp.get_columns('duty_person_configs')}
        if 'valid_from' not in cols:
            alters.append('ALTER TABLE duty_person_configs ADD COLUMN valid_from DATE')
        if 'valid_until' not in cols:
            alters.append('ALTER TABLE duty_person_configs ADD COLUMN valid_until DATE')
        if 'overtime_adjustment' not in cols:
            alters.append('ALTER TABLE duty_person_configs ADD COLUMN overtime_adjustment FLOAT NOT NULL DEFAULT 0.0')

        if 'duty_external_persons' in table_names:
            ext_cols = {c['name'] for c in insp.get_columns('duty_external_persons')}
            if 'weekly_hours_soll' not in ext_cols:
                alters.append('ALTER TABLE duty_external_persons ADD COLUMN weekly_hours_soll FLOAT')

        if 'duty_roster_columns' in table_names:
            col_cols = {c['name'] for c in insp.get_columns('duty_roster_columns')}
            if 'external_person_id' not in col_cols:
                alters.append(
                    'ALTER TABLE duty_roster_columns ADD COLUMN external_person_id INTEGER'
                )

        if 'duty_roster_entries' in table_names:
            entry_cols = {c['name'] for c in insp.get_columns('duty_roster_entries')}
            if 'hours_value' not in entry_cols:
                alters.append(
                    'ALTER TABLE duty_roster_entries ADD COLUMN hours_value FLOAT'
                )

        if 'duty_person_vacation_years' in table_names:
            vac_cols = {c['name'] for c in insp.get_columns('duty_person_vacation_years')}
            if 'vacation_days_carryover' not in vac_cols:
                alters.append(
                    'ALTER TABLE duty_person_vacation_years ADD COLUMN vacation_days_carryover FLOAT NOT NULL DEFAULT 0.0'
                )
            if 'carryover_deadline_override' not in vac_cols:
                alters.append(
                    'ALTER TABLE duty_person_vacation_years ADD COLUMN carryover_deadline_override DATE'
                )

        if 'duty_person_overtime_years' in table_names:
            ot_cols = {c['name'] for c in insp.get_columns('duty_person_overtime_years')}
            if 'overtime_hours_carryover' not in ot_cols:
                alters.append(
                    'ALTER TABLE duty_person_overtime_years ADD COLUMN overtime_hours_carryover FLOAT NOT NULL DEFAULT 0.0'
                )
            if 'overtime_adjustment' not in ot_cols:
                alters.append(
                    'ALTER TABLE duty_person_overtime_years ADD COLUMN overtime_adjustment FLOAT NOT NULL DEFAULT 0.0'
                )

        for stmt in alters:
            try:
                with db.engine.begin() as conn:
                    conn.execute(text(stmt))
                logger.info('duty_roster: Schema aktualisiert (%s)', stmt)
            except Exception:
                logger.exception('duty_roster: Schema-ALTER fehlgeschlagen: %s', stmt)
                return False

        _duty_schema_ready = True
        return True
    except Exception:
        logger.exception('duty_roster: Schema-Prüfung fehlgeschlagen')
        return False


def user_team_ids(user) -> list[int]:
    if not user or not getattr(user, 'id', None):
        return []
    return [m.team_id for m in TeamMember.query.filter_by(user_id=user.id).all()]


def get_user_teams(user) -> list[Team]:
    ids = user_team_ids(user)
    if not ids:
        return []
    return Team.query.filter(Team.id.in_(ids)).order_by(Team.name).all()


def can_plan_team(user, team_id: int) -> bool:
    """Admin, team leader, or explicit planner grant."""
    if not user or not team_id:
        return False
    if getattr(user, 'is_admin', False) or getattr(user, 'is_super_admin', False):
        return True
    if can_manage_team(user, team_id):
        return True
    return (
        DutyRosterPlanner.query.filter_by(team_id=team_id, user_id=user.id).first() is not None
    )


def can_view_team_roster(user, team_id: int) -> bool:
    if not user or not team_id:
        return False
    if getattr(user, 'is_admin', False) or getattr(user, 'is_super_admin', False):
        return True
    from app.utils.user_content_access import user_may_access_team
    if not user_may_access_team(user):
        return False
    if not is_team_section_enabled(team_id, 'duty_roster'):
        # Still allow planners/leaders to open settings even if section off? Keep strict: members need section on.
        if can_plan_team(user, team_id):
            return True
        return False
    return team_id in user_team_ids(user)


def can_view_published_roster(user, roster: DutyRoster) -> bool:
    if not roster or not roster.is_published:
        return False
    if not user:
        return False
    if getattr(user, 'is_admin', False):
        return True
    return bool(user_may_access_public(user))


def ensure_person_config(team_id: int, user_id: int) -> DutyPersonConfig:
    cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()
    if cfg:
        return cfg
    cfg = DutyPersonConfig(
        team_id=team_id,
        user_id=user_id,
        available_for_roster=True,
        vacation_days_used=0.0,
    )
    db.session.add(cfg)
    return cfg


_UNSET = object()

DUTY_ROSTER_WORK_CODES_KEY = 'duty_roster_work_codes'


def get_duty_roster_work_codes() -> dict[str, float]:
    """Liest die im Adminbereich konfigurierten Dienstplan-Kürzel (Wort -> Arbeitszeit in Std.)."""
    try:
        from app.utils.system_settings_cache import get_setting
        raw = get_setting(DUTY_ROSTER_WORK_CODES_KEY)
    except Exception:
        return {}
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    result: dict[str, float] = {}
    for k, v in parsed.items():
        code = str(k or '').strip().upper()
        if not code:
            continue
        try:
            hours = float(v)
        except (TypeError, ValueError):
            continue
        if 0 < hours <= 24.0:
            result[code] = round(hours, 2)
    return result


def save_duty_roster_work_codes(codes: dict[str, float]) -> None:
    """Speichert Dienstplan-Kürzel in den Systemeinstellungen und leert den Cache."""
    from app.utils.bot_protection import upsert_setting
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    clean: dict[str, float] = {}
    for k, v in (codes or {}).items():
        code = str(k or '').strip().upper()[:50]
        if not code:
            continue
        try:
            hours = float(v)
        except (TypeError, ValueError):
            continue
        if 0 < hours <= 24.0:
            clean[code] = round(hours, 2)
    upsert_setting(
        DUTY_ROSTER_WORK_CODES_KEY,
        json.dumps(clean, ensure_ascii=False),
        'Dienstplan-Kürzel mit Arbeitszeit (Std.)',
    )
    db.session.commit()
    invalidate_system_settings_cache()


def record_weekly_soll_change(
    team_id: int,
    user_id: int,
    new_soll: float | None,
    *,
    effective_date: date | None = None,
    previous_soll: float | None = None,
) -> None:
    """Speichert eine Änderung des Wochen-Solls ab Monatsanfang, ohne Vormonate zu überschreiben."""
    eff_date = effective_date or date.today().replace(day=1)
    existing = (
        DutyPersonSollHistory.query.filter_by(team_id=team_id, user_id=user_id)
        .order_by(DutyPersonSollHistory.valid_from.asc())
        .all()
    )
    if not existing:
        if previous_soll == new_soll:
            return
        baseline_date = date(2000, 1, 1)
        if previous_soll is not None and eff_date > baseline_date:
            db.session.add(DutyPersonSollHistory(
                team_id=team_id,
                user_id=user_id,
                weekly_hours_soll=previous_soll,
                valid_from=baseline_date,
            ))
        db.session.add(DutyPersonSollHistory(
            team_id=team_id,
            user_id=user_id,
            weekly_hours_soll=new_soll,
            valid_from=eff_date,
        ))
        return

    current_row = next((r for r in existing if r.valid_from == eff_date), None)
    if current_row:
        current_row.weekly_hours_soll = new_soll
        return

    active_before = get_weekly_soll_for_date(team_id, user_id, eff_date)
    if active_before == new_soll:
        return
    db.session.add(DutyPersonSollHistory(
        team_id=team_id,
        user_id=user_id,
        weekly_hours_soll=new_soll,
        valid_from=eff_date,
    ))


def get_weekly_soll_for_date(
    team_id: int,
    user_id: int,
    ref_date: date,
    *,
    cfg: DutyPersonConfig | None = None,
) -> float | None:
    """Gibt das für ``ref_date`` gültige Wochen-Soll zurück."""
    row = (
        DutyPersonSollHistory.query.filter(
            DutyPersonSollHistory.team_id == team_id,
            DutyPersonSollHistory.user_id == user_id,
            DutyPersonSollHistory.valid_from <= ref_date,
        )
        .order_by(DutyPersonSollHistory.valid_from.desc())
        .first()
    )
    if row is not None:
        return row.weekly_hours_soll
    has_any_history = (
        DutyPersonSollHistory.query.filter_by(team_id=team_id, user_id=user_id).first()
        is not None
    )
    if has_any_history:
        return None
    if cfg is not None:
        return cfg.weekly_hours_soll
    loaded = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()
    return loaded.weekly_hours_soll if loaded else None


def ensure_team_vacation_year(team_id: int, year: int) -> DutyTeamVacationYear:
    """Stellt sicher, dass ein Team-Urlaubsjahresdatensatz existiert."""
    target_year = int(year)
    row = DutyTeamVacationYear.query.filter_by(team_id=team_id, year=target_year).first()
    if row:
        return row
    row = DutyTeamVacationYear(team_id=team_id, year=target_year, carryover_deadline=None)
    db.session.add(row)
    return row


def get_team_carryover_deadline(team_id: int, year: int) -> date | None:
    """Generelles Enddatum („Zu nehmen bis“) für den Resturlaub eines Teams im Jahr."""
    row = DutyTeamVacationYear.query.filter_by(team_id=team_id, year=int(year)).first()
    return row.carryover_deadline if row else None


def _roster_vacation_days_split(
    team_id: int,
    user_id: int,
    year: int,
    deadline: date,
) -> tuple[float, float]:
    """Deduplizierte Urlaubstage aus Dienstplänen eines Jahres: (<= Frist, > Frist)."""
    year_start = date(int(year), 1, 1)
    year_end = date(int(year), 12, 31)
    q = (
        db.session.query(DutyRosterEntry, DutyRosterDay, DutyRoster)
        .join(DutyRosterDay, DutyRosterEntry.day_id == DutyRosterDay.id)
        .join(DutyRoster, DutyRosterDay.roster_id == DutyRoster.id)
        .join(DutyRosterColumn, DutyRosterEntry.column_id == DutyRosterColumn.id)
        .filter(
            DutyRoster.team_id == team_id,
            DutyRosterColumn.user_id == user_id,
            DutyRosterEntry.entry_type == ENTRY_TYPE_VACATION,
            DutyRosterDay.date >= year_start,
            DutyRosterDay.date <= year_end,
        )
    )
    best_by_date: dict[date, tuple[bool, float]] = {}
    for entry, day, roster in q.all():
        val = entry.vacation_days_value()
        if val <= 0.0:
            continue
        is_owner = day.date.year == roster.year and day.date.month == roster.month
        prev = best_by_date.get(day.date)
        if prev is not None and prev[0] and not is_owner:
            continue
        best_by_date[day.date] = (is_owner, val)

    before_or_on = sum(val for d, (_owner, val) in best_by_date.items() if d <= deadline)
    after = sum(val for d, (_owner, val) in best_by_date.items() if d > deadline)
    return round(before_or_on, 2), round(after, 2)


def _resolve_fallback_vacation_total(
    team_id: int,
    user_id: int,
    target_year: int,
    *,
    cfg: DutyPersonConfig | None = None,
    allow_cfg_fallback: bool = True,
) -> float | None:
    """Ermittelt den Standard-Jahresurlaubsanspruch aus Vorjahren oder DutyPersonConfig."""
    prev_row = (
        DutyPersonVacationYear.query.filter(
            DutyPersonVacationYear.team_id == team_id,
            DutyPersonVacationYear.user_id == user_id,
            DutyPersonVacationYear.year < int(target_year),
            DutyPersonVacationYear.vacation_days_total.isnot(None),
        )
        .order_by(DutyPersonVacationYear.year.desc())
        .first()
    )
    if prev_row is not None and prev_row.vacation_days_total is not None:
        return float(prev_row.vacation_days_total)

    if allow_cfg_fallback:
        if cfg is None:
            cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()
        if cfg is not None and cfg.vacation_days_total is not None:
            return float(cfg.vacation_days_total)

    return None


def _can_use_legacy_year_value(
    cfg: DutyPersonConfig | None,
    target_year: int,
    ref_year: int,
) -> bool:
    """Prüft, ob jahreslose Legacy-Werte aus DutyPersonConfig für target_year noch gelten.

    Verhindert, dass genommene Urlaubstage oder Überstunden-Korrekturen aus einem
    Vorjahr beim Jahreswechsel oder in Zukunftsjahren fälschlich übernommen werden.
    """
    if cfg is None:
        return False
    if int(target_year) != int(ref_year):
        return False
    if cfg.updated_at is not None and cfg.updated_at.year < int(target_year):
        return False
    return True


def ensure_person_vacation_year(
    team_id: int,
    user_id: int,
    year: int,
    *,
    seed_from_legacy: bool = True,
    ref_year: int | None = None,
) -> DutyPersonVacationYear:
    """Stellt sicher, dass ein Jahres-Urlaubsdatensatz für (team, user, year) existiert."""
    target_year = int(year)
    row = DutyPersonVacationYear.query.filter_by(
        team_id=team_id,
        user_id=user_id,
        year=target_year,
    ).first()
    if row:
        return row

    total = None
    used = 0.0
    if seed_from_legacy:
        cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()
        total = _resolve_fallback_vacation_total(
            team_id,
            user_id,
            target_year,
            cfg=cfg,
            allow_cfg_fallback=True,
        )
        has_any = (
            DutyPersonVacationYear.query.filter_by(team_id=team_id, user_id=user_id).first()
            is not None
        )
        check_year = int(ref_year) if ref_year is not None else date.today().year
        if (
            not has_any
            and _can_use_legacy_year_value(cfg, target_year, check_year)
            and float(cfg.vacation_days_used or 0.0) > 0.0
        ):
            used = float(cfg.vacation_days_used or 0.0)

    row = DutyPersonVacationYear(
        team_id=team_id,
        user_id=user_id,
        year=target_year,
        vacation_days_total=total,
        vacation_days_carryover=0.0,
        carryover_deadline_override=None,
        vacation_days_used=round(used, 2),
    )
    db.session.add(row)
    return row


def get_person_vacation_summary(
    team_id: int,
    user_id: int,
    year: int,
    *,
    cfg: DutyPersonConfig | None = None,
    allow_legacy_fallback: bool = True,
    as_of: date | None = None,
    team_deadline: object = _UNSET,
) -> dict:
    """Liefert Urlaubsanspruch, Resturlaub aus Vorjahr (inkl. Frist/Verfall), genommene und übrige Tage."""
    target_year = int(year)
    check_date = as_of or date.today()
    team_dl = (
        get_team_carryover_deadline(team_id, target_year)
        if team_deadline is _UNSET
        else team_deadline
    )

    row = DutyPersonVacationYear.query.filter_by(
        team_id=team_id,
        user_id=user_id,
        year=target_year,
    ).first()

    has_year_record = row is not None
    override_dl = row.carryover_deadline_override if row is not None else None
    effective_deadline = override_dl or team_dl

    if row is not None:
        total = row.vacation_days_total
        if total is None:
            total = _resolve_fallback_vacation_total(
                team_id,
                user_id,
                target_year,
                cfg=cfg,
                allow_cfg_fallback=True,
            )
        carryover = round(max(0.0, float(row.vacation_days_carryover or 0.0)), 2)
        used = round(max(0.0, float(row.vacation_days_used or 0.0)), 2)
    else:
        total = _resolve_fallback_vacation_total(
            team_id,
            user_id,
            target_year,
            cfg=cfg,
            allow_cfg_fallback=True,
        )
        carryover = 0.0
        used = 0.0
        if allow_legacy_fallback:
            has_any = (
                DutyPersonVacationYear.query.filter_by(team_id=team_id, user_id=user_id).first()
                is not None
            )
            if not has_any:
                if cfg is None:
                    cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()
                if (
                    _can_use_legacy_year_value(cfg, target_year, check_date.year)
                    and float(cfg.vacation_days_used or 0.0) > 0.0
                ):
                    used = round(max(0.0, float(cfg.vacation_days_used or 0.0)), 2)

    roster_before = 0.0
    roster_total = 0.0
    if carryover > 0.0 and effective_deadline is not None:
        roster_before, roster_after = _roster_vacation_days_split(
            team_id, user_id, target_year, effective_deadline
        )
        roster_total = round(roster_before + roster_after, 2)
        manual_extra = max(0.0, round(used - roster_total, 2))
        used_in_time = round(min(used, roster_before + manual_extra), 2)
        carryover_used_in_time = round(min(carryover, used_in_time), 2)
        if check_date > effective_deadline:
            carryover_expired = round(max(0.0, carryover - carryover_used_in_time), 2)
            carryover_open = 0.0
            carryover_is_expired = carryover_expired > 0.0
        else:
            carryover_expired = 0.0
            carryover_open = round(max(0.0, carryover - carryover_used_in_time), 2)
            carryover_is_expired = False
        carryover_effective = round(max(0.0, carryover - carryover_expired), 2)
    else:
        carryover_expired = 0.0
        carryover_is_expired = False
        carryover_open = round(max(0.0, carryover - min(carryover, used)), 2)
        carryover_effective = carryover

    if total is None and carryover <= 0.0:
        available = None
        remaining = None
    else:
        available = round(float(total or 0.0) + carryover_effective, 2)
        remaining = round(max(0.0, available - used), 2)

    return {
        'year': target_year,
        'total': total,
        'carryover': carryover,
        'carryover_effective': carryover_effective,
        'carryover_expired': carryover_expired,
        'carryover_open': carryover_open,
        'carryover_is_expired': carryover_is_expired,
        'carryover_deadline': effective_deadline,
        'carryover_deadline_override': override_dl,
        'carryover_deadline_team': team_dl,
        'roster_used_before_deadline': roster_before,
        'roster_used_total': roster_total,
        'available': available,
        'used': used,
        'remaining': remaining,
        'has_year_record': has_year_record,
    }


def get_team_vacation_years(team_id: int, selected_year: int | None = None) -> list[int]:
    """Auswählbare Jahre für die Urlaubsverwaltung eines Teams."""
    today_year = date.today().year
    years = {today_year - 1, today_year, today_year + 1}
    if selected_year is not None:
        years.add(int(selected_year))
    for (y,) in db.session.query(DutyPersonVacationYear.year).filter_by(team_id=team_id).distinct().all():
        if y is not None:
            years.add(int(y))
    for (y,) in db.session.query(DutyTeamVacationYear.year).filter_by(team_id=team_id).distinct().all():
        if y is not None:
            years.add(int(y))
    for (y,) in db.session.query(DutyPersonOvertimeYear.year).filter_by(team_id=team_id).distinct().all():
        if y is not None:
            years.add(int(y))
    for (y,) in db.session.query(DutyRoster.year).filter_by(team_id=team_id).distinct().all():
        if y is not None:
            years.add(int(y))
    return sorted(years)


def ensure_person_overtime_year(
    team_id: int,
    user_id: int,
    year: int,
    *,
    seed_from_legacy: bool = False,
    ref_year: int | None = None,
) -> DutyPersonOvertimeYear:
    """Stellt sicher, dass ein Jahres-Überstundendatensatz für (team, user, year) existiert."""
    target_year = int(year)
    row = DutyPersonOvertimeYear.query.filter_by(
        team_id=team_id,
        user_id=user_id,
        year=target_year,
    ).first()
    if row:
        return row

    adj = 0.0
    if seed_from_legacy:
        has_any = (
            DutyPersonOvertimeYear.query.filter_by(team_id=team_id, user_id=user_id).first()
            is not None
        )
        if not has_any:
            cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()
            check_year = int(ref_year) if ref_year is not None else date.today().year
            if (
                _can_use_legacy_year_value(cfg, target_year, check_year)
                and float(cfg.overtime_adjustment or 0.0) != 0.0
            ):
                adj = round(float(cfg.overtime_adjustment or 0.0), 2)

    row = DutyPersonOvertimeYear(
        team_id=team_id,
        user_id=user_id,
        year=target_year,
        overtime_hours_carryover=0.0,
        overtime_adjustment=adj,
    )
    db.session.add(row)
    return row


def get_person_overtime_summary(
    team_id: int,
    user_id: int,
    year: int,
    *,
    cfg: DutyPersonConfig | None = None,
    allow_legacy_fallback: bool = True,
    as_of: date | None = None,
) -> dict:
    """Liefert Übertrag aus Vorjahr, Korrektur, erfasste Stunden und Gesamt-Überstunden pro Jahr."""
    target_year = int(year)
    today = date.today()
    if as_of is not None:
        ref = as_of
    elif target_year == today.year:
        ref = today
    else:
        ref = date(target_year, 12, 31)

    year_start = date(target_year, 1, 1)
    year_end = date(target_year, 12, 31)
    effective_ref = min(max(ref, year_start), year_end)

    if cfg is None:
        cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()

    weekly_soll = get_weekly_soll_for_date(team_id, user_id, effective_ref, cfg=cfg)

    row = DutyPersonOvertimeYear.query.filter_by(
        team_id=team_id,
        user_id=user_id,
        year=target_year,
    ).first()
    has_year_record = row is not None

    if row is not None:
        carryover = round(float(row.overtime_hours_carryover or 0.0), 2)
        adj = round(float(row.overtime_adjustment or 0.0), 2)
    else:
        carryover = 0.0
        adj = 0.0
        if allow_legacy_fallback:
            has_any = (
                DutyPersonOvertimeYear.query.filter_by(team_id=team_id, user_id=user_id).first()
                is not None
            )
            if (
                not has_any
                and _can_use_legacy_year_value(cfg, target_year, effective_ref.year)
                and float(cfg.overtime_adjustment or 0.0) != 0.0
            ):
                adj = round(float(cfg.overtime_adjustment or 0.0), 2)

    weeks = weekly_overtime_breakdown(user_id, year_start, effective_ref, team_id=team_id)
    ot_vals = [w['overtime_hours'] for w in weeks if w['overtime_hours'] is not None]
    if ot_vals:
        earned = round(sum(ot_vals), 2)
    elif weekly_soll is not None:
        earned = 0.0
    else:
        earned = None

    future_ua = 0.0
    if effective_ref < year_end:
        future_ua = _overtime_reduction_hours(
            user_id,
            effective_ref + timedelta(days=1),
            year_end,
            team_id=team_id,
        )
    if future_ua > 0:
        if earned is not None:
            earned = round(earned - future_ua, 2)
        else:
            earned = round(-future_ua, 2)

    if earned is not None:
        total = round(earned + carryover + adj, 2)
    elif carryover != 0.0 or adj != 0.0:
        total = round(carryover + adj, 2)
    else:
        total = None

    return {
        'year': target_year,
        'carryover': carryover,
        'adjustment': adj,
        'earned': earned,
        'total': total,
        'has_year_record': has_year_record,
    }


def adjust_vacation_days_for_entry_change(
    team_id: int,
    user_id: int | None,
    *,
    was_vacation: bool = False,
    is_vacation: bool = False,
    days: float = 1.0,
    old_days: float | None = None,
    new_days: float | None = None,
    year: int | None = None,
    as_of: date | None = None,
) -> float | None:
    """Zählt Resturlaub pro Jahr: unterstützt volle (1.0) und halbe (0.5) Urlaubstage.

    Gibt den neuen Resturlaub für das Zieljahr zurück (oder None ohne Soll/Stammdaten).
    """
    target_year = int(year) if year is not None else date.today().year
    if old_days is None:
        old_days = float(days) if was_vacation else 0.0
    if new_days is None:
        new_days = float(days) if is_vacation else 0.0

    delta = round(float(new_days) - float(old_days), 2)
    if not user_id or delta == 0.0:
        if not user_id:
            return None
        return get_person_vacation_summary(team_id, user_id, target_year, as_of=as_of)['remaining']

    vac_row = ensure_person_vacation_year(
        team_id,
        user_id,
        target_year,
        seed_from_legacy=True,
        ref_year=(as_of.year if as_of else date.today().year),
    )
    used = float(vac_row.vacation_days_used or 0.0)
    used = max(0.0, used + delta)
    vac_row.vacation_days_used = round(used, 2)

    if target_year == date.today().year:
        cfg = ensure_person_config(team_id, user_id)
        cfg.vacation_days_used = vac_row.vacation_days_used

    db.session.flush()
    return get_person_vacation_summary(team_id, user_id, target_year, as_of=as_of)['remaining']


def release_vacation_days_for_deleted_entries(
    roster: DutyRoster,
    *,
    column_id: int | None = None,
) -> None:
    """Schreibt Urlaubstage gut, wenn ein Plan oder eine Spalte gelöscht wird."""
    q = (
        db.session.query(DutyRosterEntry, DutyRosterDay, DutyRosterColumn)
        .join(DutyRosterDay, DutyRosterEntry.day_id == DutyRosterDay.id)
        .join(DutyRosterColumn, DutyRosterEntry.column_id == DutyRosterColumn.id)
        .filter(
            DutyRosterDay.roster_id == roster.id,
            DutyRosterColumn.user_id.isnot(None),
            DutyRosterEntry.entry_type == ENTRY_TYPE_VACATION,
        )
    )
    if column_id is not None:
        q = q.filter(DutyRosterColumn.id == column_id)

    rows = q.all()
    if not rows:
        return

    user_ids = {col.user_id for _, _, col in rows if col.user_id is not None}
    dates = {day.date for _, day, _ in rows}
    peer_pairs = (
        set(
            db.session.query(DutyRosterColumn.user_id, DutyRosterDay.date)
            .join(DutyRosterEntry, DutyRosterEntry.column_id == DutyRosterColumn.id)
            .join(DutyRosterDay, DutyRosterEntry.day_id == DutyRosterDay.id)
            .join(DutyRoster, DutyRosterDay.roster_id == DutyRoster.id)
            .filter(
                DutyRoster.team_id == roster.team_id,
                DutyRoster.id != roster.id,
                DutyRosterColumn.user_id.in_(user_ids),
                DutyRosterDay.date.in_(dates),
                DutyRosterEntry.entry_type == ENTRY_TYPE_VACATION,
            )
            .all()
        )
        if user_ids and dates else set()
    )

    today = date.today()
    for entry, day, col in rows:
        vac_days = entry.vacation_days_value()
        if vac_days <= 0.0:
            continue
        if (col.user_id, day.date) in peer_pairs:
            continue
        adjust_vacation_days_for_entry_change(
            roster.team_id,
            col.user_id,
            old_days=vac_days,
            new_days=0.0,
            year=day.date.year,
            as_of=today,
        )


def get_or_create_person_configs(team_id: int) -> list[DutyPersonConfig]:
    members = TeamMember.query.filter_by(team_id=team_id).all()
    configs = []
    for m in members:
        configs.append(ensure_person_config(team_id, m.user_id))
    db.session.flush()
    return configs


def available_roster_users(team_id: int, range_start: date | None = None, range_end: date | None = None):
    """Team-User die im Plan erscheinen (optional Zeitraum-Filter)."""
    from app.models.user import User

    configs = {
        c.user_id: c
        for c in DutyPersonConfig.query.filter_by(team_id=team_id).all()
    }
    members = (
        TeamMember.query.filter_by(team_id=team_id)
        .join(User, User.id == TeamMember.user_id)
        .order_by(User.first_name, User.last_name)
        .all()
    )
    result = []
    for m in members:
        cfg = configs.get(m.user_id)
        if cfg is None:
            result.append(m.user)
            continue
        if not cfg.available_for_roster:
            continue
        if range_start and range_end and not cfg.overlaps_range(range_start, range_end):
            continue
        result.append(m.user)
    return result


def available_external_persons(team_id: int, range_start: date | None = None, range_end: date | None = None):
    q = DutyExternalPerson.query.filter_by(team_id=team_id, is_active=True).order_by(
        DutyExternalPerson.sort_order, DutyExternalPerson.name
    )
    result = []
    for p in q.all():
        if range_start and range_end and not p.overlaps_range(range_start, range_end):
            continue
        result.append(p)
    return result


def column_active_on(
    column: DutyRosterColumn,
    d: date,
    person_configs: dict[int, DutyPersonConfig] | None = None,
) -> bool:
    """Ob die Person an diesem Tag im Plan aktiv ist (Start/Ende)."""
    if column.user_id:
        cfg = None
        if person_configs is not None:
            cfg = person_configs.get(column.user_id)
        elif column.roster:
            cfg = DutyPersonConfig.query.filter_by(
                team_id=column.roster.team_id, user_id=column.user_id
            ).first()
        if cfg:
            return cfg.is_active_on(d)
        return True
    if column.external_person:
        return column.external_person.is_active_on(d)
    return True


def full_week_date_range(year: int, month: int) -> tuple[date, date]:
    """Montag der ersten KW bis Sonntag der letzten KW, die den Monat berühren."""
    month_start = date(year, month, 1)
    last_day = monthrange(year, month)[1]
    month_end = date(year, month, last_day)
    # Montag = weekday 0
    range_start = month_start - timedelta(days=month_start.weekday())
    range_end = month_end + timedelta(days=(6 - month_end.weekday()))
    return range_start, range_end


def bootstrap_roster_days(roster: DutyRoster) -> list[DutyRosterDay]:
    """Create day rows for full weeks (Mon–Sun) covering the calendar month."""
    existing = {d.date: d for d in roster.days}
    created = []
    range_start, range_end = full_week_date_range(roster.year, roster.month)
    d = range_start
    while d <= range_end:
        if d not in existing:
            day = DutyRosterDay(
                roster_id=roster.id,
                date=d,
                weekday=WEEKDAY_NAMES_DE[d.weekday()],
            )
            db.session.add(day)
            created.append(day)
        d += timedelta(days=1)
    db.session.flush()
    return created


def day_is_in_roster_month(day: DutyRosterDay, roster: DutyRoster | None = None) -> bool:
    r = roster or day.roster
    if not r:
        return True
    return day.date.year == r.year and day.date.month == r.month


def bootstrap_columns_from_team(roster: DutyRoster) -> list[DutyRosterColumn]:
    """Spalten für aktive Team-/Externe Personen ergänzen (Zeitraum = Planmonat inkl. KW)."""
    range_start, range_end = full_week_date_range(roster.year, roster.month)
    existing_user_ids = {c.user_id for c in roster.columns if c.user_id}
    existing_ext_ids = {c.external_person_id for c in roster.columns if c.external_person_id}
    max_order = max((c.sort_order for c in roster.columns), default=-1)
    created = []

    for user in available_roster_users(roster.team_id, range_start, range_end):
        if user.id in existing_user_ids:
            continue
        max_order += 1
        col = DutyRosterColumn(
            roster_id=roster.id,
            user_id=user.id,
            sort_order=max_order,
            show_in_plan=True,
        )
        db.session.add(col)
        created.append(col)

    for ext in available_external_persons(roster.team_id, range_start, range_end):
        if ext.id in existing_ext_ids:
            continue
        max_order += 1
        col = DutyRosterColumn(
            roster_id=roster.id,
            external_person_id=ext.id,
            external_name=ext.name,
            sort_order=max_order,
            show_in_plan=True,
        )
        db.session.add(col)
        created.append(col)

    db.session.flush()
    return created


def create_monthly_roster(team_id: int, year: int, month: int, created_by_id: int | None, title: str | None = None) -> DutyRoster:
    """Titel kommt immer aus Monat/Jahr (display_title); Parameter title wird ignoriert."""
    roster = DutyRoster(
        team_id=team_id,
        year=year,
        month=month,
        title=None,
        is_published=False,
        created_by_id=created_by_id,
    )
    db.session.add(roster)
    db.session.flush()
    bootstrap_roster_days(roster)
    bootstrap_columns_from_team(roster)
    pull_boundary_days_from_owners(roster)
    return roster


def parse_time(raw: str) -> time | None:
    """Parst Uhrzeiten: ``8``, ``8:00``, ``17:30``, ``8.30``, ``24:00``."""
    raw = (raw or '').strip().lower()
    if not raw:
        return None
    # 24:00 = Mitternacht Folgetag (Anzeige oft so in Excel-Plänen)
    if raw in ('24:00', '24.00', '24:00:00', '24'):
        return time(0, 0)

    # Nur Ziffern: 8 → 08:00; 830/1730 → 8:30/17:30
    if raw.isdigit():
        if len(raw) <= 2:
            hour = int(raw)
            if 0 <= hour <= 23:
                return time(hour, 0)
            if hour == 24:
                return time(0, 0)
            return None
        if len(raw) == 3:
            hour, minute = int(raw[0]), int(raw[1:])
        elif len(raw) == 4:
            hour, minute = int(raw[:2]), int(raw[2:])
        else:
            return None
        if hour == 24 and minute == 0:
            return time(0, 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return time(hour, minute)
        return None

    normalized = raw.replace('.', ':')
    for fmt in ('%H:%M', '%H:%M:%S'):
        try:
            return datetime.strptime(normalized, fmt).time()
        except ValueError:
            continue
    return None


_UA_RE = re.compile(r'^-\s*(\d+(?:[.,]\d+)?)\s*(?:h|std\.?|stunden?)?$', re.IGNORECASE)


def is_half_day_vacation_holiday(d: date | None) -> bool:
    """Heiligabend (24.12.) und Silvester (31.12.) zählen generell als halber Urlaubstag."""
    return bool(d and d.month == 12 and d.day in (24, 31))


def parse_cell_value(raw: str, day_date: date | None = None) -> dict:
    """Parse free-text cell into entry fields.

    Erkannt: Zeiten (``8-17``, ``8 - 17:30``), Überstundenabbau (``-4``, ``-8`` -> ``ÜA``),
    Urlaub (``URLAUB``, ``0,5 URLAUB``, ``0.5U``, halber Tag an 24.12./31.12.), Krank.
    Alles andere bleibt Freitext (Notiz), z.B. ``Halloween``, ``Seminar``.
    """
    text = (raw or '').strip()
    if not text:
        return {'clear': True}

    ua_match = _UA_RE.match(text)
    if ua_match:
        hours_val = float(ua_match.group(1).replace(',', '.'))
        if hours_val > 0:
            return {
                'entry_type': ENTRY_TYPE_OVERTIME_REDUCTION,
                'label': 'ÜA',
                'hours_value': round(hours_val, 2),
                'start_time': None,
                'end_time': None,
                'ends_next_day': False,
            }

    # Groß-/Kleinschreibung egal; Umlaute normalisieren
    key = (
        text.upper()
        .replace('Ä', 'AE')
        .replace('Ö', 'OE')
        .replace('Ü', 'UE')
        .replace('ß', 'SS')
    )
    key_compact = ''.join(key.split())
    half_vac_tokens = {
        '0.5U', '0,5U', '0.5UR', '0,5UR', '0.5URLAUB', '0,5URLAUB', '0.5URLAUBSTAG', '0,5URLAUBSTAG',
        '1/2U', '1/2UR', '1/2URLAUB', '½U', '½UR', '½URLAUB',
        'U0.5', 'U0,5', 'UR0.5', 'UR0,5', 'URLAUB0.5', 'URLAUB0,5', 'URLAUB1/2', 'URLAUB½',
        'HALBERURLAUB', 'HALBURLAUB', 'HALBU', 'HALBERU', 'URLAUBHALB',
    }
    if key_compact in half_vac_tokens:
        return {
            'entry_type': ENTRY_TYPE_VACATION,
            'label': '0,5 URLAUB',
            'hours_value': 0.5,
            'start_time': None,
            'end_time': None,
            'ends_next_day': False,
        }
    if key_compact in ('URLAUB', 'UR', 'URLAUBSTAG', 'U'):
        vac_days = 0.5 if is_half_day_vacation_holiday(day_date) else 1.0
        return {
            'entry_type': ENTRY_TYPE_VACATION,
            'label': '0,5 URLAUB' if vac_days == 0.5 else 'URLAUB',
            'hours_value': vac_days,
            'start_time': None,
            'end_time': None,
            'ends_next_day': False,
        }
    if key_compact in ('KRANK', 'KK', 'KRANKHEIT'):
        return {
            'entry_type': 'sick',
            'label': 'KRANK',
            'hours_value': None,
            'start_time': None,
            'end_time': None,
            'ends_next_day': False,
        }
    if key_compact in ('FEIERTAG', 'FT', 'FEIER'):
        return {
            'entry_type': ENTRY_TYPE_HOLIDAY,
            'label': 'FEIERTAG',
            'hours_value': None,
            'start_time': None,
            'end_time': None,
            'ends_next_day': False,
        }

    # Admin-konfigurierte Arbeitszeit-Kürzel (z. B. TJP -> 8.0 Std.)
    work_codes = get_duty_roster_work_codes()
    if work_codes:
        code_hours = work_codes.get(text.upper())
        if code_hours is not None:
            return {
                'entry_type': ENTRY_TYPE_SHIFT,
                'label': text[:200],
                'hours_value': round(code_hours, 2),
                'start_time': None,
                'end_time': None,
                'ends_next_day': False,
            }

    # Zeitspanne nur wenn BEIDE Seiten gültige Uhrzeiten sind
    for sep in ('–', '—', ' bis ', ' bis', ' - ', '-'):
        if sep not in text:
            continue
        left, right = text.split(sep, 1)
        start = parse_time(left)
        end_raw = (right or '').strip()
        end_is_midnight = end_raw.lower().replace('.', ':') in (
            '24:00', '24:00:00', '24', '24.00',
        )
        end = parse_time(right)
        if start and end:
            ends_next = end_is_midnight or end <= start
            return {
                'entry_type': ENTRY_TYPE_SHIFT,
                'label': None,
                'hours_value': None,
                'start_time': start,
                'end_time': end,
                'ends_next_day': ends_next,
            }
        # Kein gültiges Zeitpaar → als Freitext behalten (nicht weiter raten)
        break

    # Fallback: unveränderter Freitext
    return {
        'entry_type': 'note',
        'label': text[:200],
        'hours_value': None,
        'start_time': None,
        'end_time': None,
        'ends_next_day': False,
    }


def entry_map_for_roster(roster: DutyRoster) -> dict[tuple[int, int], DutyRosterEntry]:
    """Map (day_id, column_id) -> entry."""
    day_ids = [d.id for d in roster.days]
    if not day_ids:
        return {}
    entries = DutyRosterEntry.query.filter(DutyRosterEntry.day_id.in_(day_ids)).all()
    return {(e.day_id, e.column_id): e for e in entries}


def planned_hours_for_column(roster: DutyRoster, column_id: int, week: int | None = None) -> float:
    total = 0.0
    entries = entry_map_for_roster(roster)
    for day in roster.days:
        if week is not None and day.iso_week != week:
            continue
        e = entries.get((day.id, column_id))
        if e:
            total += e.duration_hours()
    return round(total, 2)


def planned_hours_by_column_week(roster: DutyRoster) -> dict[int, dict[int, float]]:
    """column_id -> {iso_week -> hours}."""
    result: dict[int, dict[int, float]] = {}
    entries = entry_map_for_roster(roster)
    for day in roster.days:
        week = day.iso_week
        for col in roster.columns:
            e = entries.get((day.id, col.id))
            if not e:
                continue
            hours = e.duration_hours()
            if hours <= 0:
                continue
            result.setdefault(col.id, {})
            result[col.id][week] = round(result[col.id].get(week, 0.0) + hours, 2)
    return result


def kw_color_for_week(week: int) -> str:
    """Stabile KW-Farbe über Monatsgrenzen hinweg (gleicher Index pro ISO-Woche)."""
    return KW_COLORS[(int(week) - 1) % len(KW_COLORS)]


def week_boundary_rows(
    days: Iterable[DutyRosterDay],
    roster: DutyRoster | None = None,
) -> list[dict]:
    """Build render rows: KW separators + day rows with alternating colors."""
    rows = []
    last_week = None
    day_list = list(days)
    if roster is None and day_list:
        roster = day_list[0].roster
    for day in day_list:
        week = day.iso_week
        color = kw_color_for_week(week)
        if week != last_week:
            rows.append({
                'kind': 'kw',
                'week': week,
                'color': color,
            })
            last_week = week
        in_month = day_is_in_roster_month(day, roster)
        rows.append({
            'kind': 'day',
            'day': day,
            'color': day.row_color or color,
            'week': week,
            'out_of_month': not in_month,
        })
    return rows


def _column_match_key(col: DutyRosterColumn) -> tuple | None:
    if col.user_id:
        return ('u', col.user_id)
    if col.external_person_id:
        return ('e', col.external_person_id)
    name = (col.external_name or '').strip().lower()
    return ('n', name) if name else None


def find_roster_for_month(
    team_id: int,
    year: int,
    month: int,
    *,
    published_only: bool = False,
) -> DutyRoster | None:
    q = DutyRoster.query.filter_by(team_id=team_id, year=year, month=month)
    if published_only:
        q = q.filter_by(is_published=True)
    return q.first()


def shift_year_month(year: int, month: int, delta: int) -> tuple[int, int]:
    month += delta
    while month < 1:
        month += 12
        year -= 1
    while month > 12:
        month -= 12
        year += 1
    return year, month


def copy_day_data(source_roster: DutyRoster, target_roster: DutyRoster, day_date: date) -> bool:
    """Kopiert Farbe, WAS IST LOS? und Zellenzeiten für ein Datum zwischen zwei Plänen."""
    if source_roster.id == target_roster.id:
        return False
    src_day = next((d for d in source_roster.days if d.date == day_date), None)
    tgt_day = next((d for d in target_roster.days if d.date == day_date), None)
    if not src_day or not tgt_day:
        return False

    tgt_day.whats_happening = src_day.whats_happening
    tgt_day.row_color = src_day.row_color

    src_by_key = {_column_match_key(c): c for c in source_roster.columns if _column_match_key(c)}
    tgt_by_key = {_column_match_key(c): c for c in target_roster.columns if _column_match_key(c)}
    src_entries = entry_map_for_roster(source_roster)
    tgt_entries_by_col = {
        e.column_id: e
        for e in DutyRosterEntry.query.filter_by(day_id=tgt_day.id).all()
    }

    for key, tgt_col in tgt_by_key.items():
        src_col = src_by_key.get(key)
        if not src_col:
            continue
        src_e = src_entries.get((src_day.id, src_col.id))
        tgt_e = tgt_entries_by_col.get(tgt_col.id)
        if not src_e:
            if tgt_e:
                db.session.delete(tgt_e)
            continue
        if not tgt_e:
            tgt_e = DutyRosterEntry(day_id=tgt_day.id, column_id=tgt_col.id)
            db.session.add(tgt_e)
        tgt_e.entry_type = src_e.entry_type
        tgt_e.label = src_e.label
        tgt_e.hours_value = src_e.hours_value
        tgt_e.start_time = src_e.start_time
        tgt_e.end_time = src_e.end_time
        tgt_e.ends_next_day = bool(src_e.ends_next_day)
    return True


def pull_boundary_days_from_owners(roster: DutyRoster) -> bool:
    """Übernimmt Farbe/Zeiten für Tage außerhalb des Planmonats vom Eigentümer-Monat."""
    changed = False
    for day in list(roster.days):
        if day_is_in_roster_month(day, roster):
            continue
        owner = find_roster_for_month(roster.team_id, day.date.year, day.date.month)
        if owner and owner.id != roster.id:
            if copy_day_data(owner, roster, day.date):
                changed = True
    return changed


def push_day_to_peer_rosters(roster: DutyRoster, day_date: date) -> None:
    """Spiegelt einen Tag in alle anderen Team-Pläne, die dieses Datum enthalten."""
    peers = DutyRoster.query.filter(
        DutyRoster.team_id == roster.team_id,
        DutyRoster.id != roster.id,
    ).all()
    for peer in peers:
        if any(d.date == day_date for d in peer.days):
            copy_day_data(roster, peer, day_date)


def resolve_pager_target(
    roster: DutyRoster,
    view: str,
    focus: date | None,
    delta: int,
    *,
    published_only: bool = False,
) -> dict | None:
    """Ziel für Prev/Next. None = Blättern nicht möglich (kein Nachbarplan)."""
    focus = focus or roster.month_start
    if view == 'month':
        y, m = shift_year_month(roster.year, roster.month, delta)
        other = find_roster_for_month(roster.team_id, y, m, published_only=published_only)
        if not other:
            return None
        return {'roster_id': other.id, 'focus': other.month_start}

    step = 1 if view == 'day' else 7
    target = focus + timedelta(days=step * delta)
    current_dates = {d.date for d in roster.days}
    if target in current_dates:
        return {'roster_id': roster.id, 'focus': target}

    other = find_roster_for_month(
        roster.team_id, target.year, target.month, published_only=published_only
    )
    if not other:
        return None
    # Nachbarplan hat den Tag evtl. noch nicht (Fransen) — trotzdem dorthin
    return {'roster_id': other.id, 'focus': target}


def partition_rosters_by_current_month(rosters: list[DutyRoster], today: date | None = None) -> dict:
    """Aktueller Monat, dann zukünftige (aufsteigend), dann vergangene (absteigend)."""
    today = today or date.today()
    current, future, past = [], [], []
    for r in rosters:
        key = (r.year, r.month)
        if key == (today.year, today.month):
            current.append(r)
        elif key > (today.year, today.month):
            future.append(r)
        else:
            past.append(r)
    future.sort(key=lambda r: (r.year, r.month))
    past.sort(key=lambda r: (r.year, r.month), reverse=True)
    return {'current': current, 'future': future, 'past': past}


def _month_slot(year: int, month: int, roster: DutyRoster | None, *, kind: str) -> dict:
    return {
        'year': year,
        'month': month,
        'label': f'{MONTH_NAMES_DE[month - 1]} - {year}',
        'roster': roster,
        'kind': kind,  # current | upcoming | past
    }


def build_team_month_slots(
    rosters: list[DutyRoster],
    today: date | None = None,
    *,
    upcoming_count: int = 2,
    past_create_months: int = 12,
) -> dict:
    """Monats-Slots für Team-Index: aktuell + nächste Monate, ggf. Anlege-Platzhalter; Vergangenheit nachträglich."""
    today = today or date.today()
    by_key = {(r.year, r.month): r for r in rosters}

    forward = []
    for offset in range(0, upcoming_count + 1):
        y, m = shift_year_month(today.year, today.month, offset)
        kind = 'current' if offset == 0 else 'upcoming'
        forward.append(_month_slot(y, m, by_key.get((y, m)), kind=kind))

    # Weitere bereits angelegte Zukunftsmonate jenseits der Platzhalter
    covered = {(s['year'], s['month']) for s in forward}
    extra_future = []
    for r in sorted(
        (r for r in rosters if (r.year, r.month) > (today.year, today.month)),
        key=lambda r: (r.year, r.month),
    ):
        if (r.year, r.month) in covered:
            continue
        extra_future.append(_month_slot(r.year, r.month, r, kind='upcoming'))

    past_existing = []
    past_create = []
    for offset in range(1, past_create_months + 1):
        y, m = shift_year_month(today.year, today.month, -offset)
        roster = by_key.get((y, m))
        if roster:
            past_existing.append(_month_slot(y, m, roster, kind='past'))
        else:
            past_create.append(_month_slot(y, m, None, kind='past'))

    # Ältere vorhandene Pläne jenseits des Fensters
    window_past = {(s['year'], s['month']) for s in past_existing}
    for r in sorted(
        (r for r in rosters if (r.year, r.month) < (today.year, today.month)),
        key=lambda r: (r.year, r.month),
        reverse=True,
    ):
        if (r.year, r.month) in window_past:
            continue
        past_existing.append(_month_slot(r.year, r.month, r, kind='past'))

    return {
        'forward': forward,
        'extra_future': extra_future,
        'past_existing': past_existing,
        'past_create': past_create,
    }


def get_private_visible_teams(user) -> tuple[list[Team], list[Team], bool]:
    """Ermittelt (alle_member_teams, sichtbare_teams, ist_gefiltert) für die Privat-Ansicht."""
    all_teams = get_user_teams(user)
    if not all_teams or not user or not getattr(user, 'id', None):
        return all_teams, list(all_teams), False

    pref = DutyPrivatePreference.query.filter_by(user_id=user.id).first()
    saved_ids = pref.get_visible_team_ids() if pref else None
    if saved_ids is None:
        return all_teams, list(all_teams), False

    saved_set = set(saved_ids)
    visible = [t for t in all_teams if t.id in saved_set]
    if not visible or len(visible) == len(all_teams):
        return all_teams, list(all_teams), False
    return all_teams, visible, True


def work_hours_ist(
    user_id: int,
    start: date | None = None,
    end: date | None = None,
    team_id: int | None = None,
    *,
    team_ids: Iterable[int] | None = None,
    include_unassigned: bool = False,
) -> float:
    q = DutyTimeEntry.query.filter(
        DutyTimeEntry.user_id == user_id,
        DutyTimeEntry.entry_type == TIME_ENTRY_WORK,
    )
    if start is not None:
        q = q.filter(DutyTimeEntry.date >= start)
    if end is not None:
        q = q.filter(DutyTimeEntry.date <= end)
    if team_id is not None:
        q = q.filter(DutyTimeEntry.team_id == team_id)
    elif team_ids is not None:
        ids = [int(tid) for tid in team_ids]
        if ids and include_unassigned:
            q = q.filter(db.or_(DutyTimeEntry.team_id.in_(ids), DutyTimeEntry.team_id.is_(None)))
        elif ids:
            q = q.filter(DutyTimeEntry.team_id.in_(ids))
        elif include_unassigned:
            q = q.filter(DutyTimeEntry.team_id.is_(None))
        else:
            return 0.0
    total = 0.0
    for e in q.all():
        total += e.duration_hours()
    return round(total, 2)


def daily_soll_hours(weekly_hours: float | None, workdays_per_week: float = 5.0) -> float | None:
    """Tages-Soll aus Wochen-Soll (Standard: 5 Arbeitstage)."""
    if weekly_hours is None:
        return None
    if workdays_per_week <= 0:
        return None
    return float(weekly_hours) / float(workdays_per_week)


def signed_hours_minutes_parts(diff_hours: float) -> dict:
    """Zerlegt eine Stundendifferenz in Vorzeichen, Stunden und Minuten."""
    total_minutes = int(round(float(diff_hours) * 60.0))
    if total_minutes > 0:
        sign = '+'
    elif total_minutes < 0:
        sign = '-'
    else:
        sign = '0'
    hours, minutes = divmod(abs(total_minutes), 60)
    return {
        'sign': sign,
        'hours': hours,
        'minutes': minutes,
        'total_minutes': total_minutes,
        'diff_hours': round(float(diff_hours), 2),
    }


def _overtime_reduction_hours(
    user_id: int,
    start: date,
    end: date | None = None,
    team_id: int | None = None,
) -> float:
    """Summe der ÜA-Stunden (Überstundenabbau) im Zeitraum, dedupliziert über Monatsgrenzen."""
    q = (
        db.session.query(DutyRosterEntry, DutyRosterDay, DutyRoster)
        .join(DutyRosterDay, DutyRosterEntry.day_id == DutyRosterDay.id)
        .join(DutyRoster, DutyRosterDay.roster_id == DutyRoster.id)
        .join(DutyRosterColumn, DutyRosterEntry.column_id == DutyRosterColumn.id)
        .filter(
            DutyRosterColumn.user_id == user_id,
            DutyRosterEntry.entry_type == ENTRY_TYPE_OVERTIME_REDUCTION,
            DutyRosterDay.date >= start,
        )
    )
    if end is not None:
        q = q.filter(DutyRosterDay.date <= end)
    if team_id:
        q = q.filter(DutyRoster.team_id == team_id)

    best_by_key: dict[tuple[int, date], tuple[bool, float]] = {}
    for entry, day, roster in q.all():
        is_owner = day.date.year == roster.year and day.date.month == roster.month
        key = (roster.team_id, day.date)
        prev = best_by_key.get(key)
        if prev is not None and prev[0] and not is_owner:
            continue
        best_by_key[key] = (is_owner, entry.overtime_reduction_hours())

    return round(sum(val for _owner, val in best_by_key.values()), 2)


def _planned_shift_hours_by_date(
    user_id: int,
    start: date,
    end: date,
    team_id: int | None = None,
) -> tuple[dict[tuple[int, date], float], set[tuple[int, int, int]]]:
    """Geplante Netto-Schichtstunden pro (team_id, date) sowie vorhandene Roster-Monate."""
    q = (
        db.session.query(DutyRosterEntry, DutyRosterDay, DutyRoster)
        .join(DutyRosterDay, DutyRosterEntry.day_id == DutyRosterDay.id)
        .join(DutyRoster, DutyRosterDay.roster_id == DutyRoster.id)
        .join(DutyRosterColumn, DutyRosterEntry.column_id == DutyRosterColumn.id)
        .filter(
            DutyRosterColumn.user_id == user_id,
            DutyRosterEntry.entry_type == ENTRY_TYPE_SHIFT,
            DutyRosterDay.date >= start,
            DutyRosterDay.date <= end,
        )
    )
    if team_id:
        q = q.filter(DutyRoster.team_id == team_id)

    best_by_key: dict[tuple[int, date], tuple[bool, float]] = {}
    for entry, day, roster in q.all():
        dur = entry.duration_hours()
        if dur <= 0:
            continue
        is_owner = day.date.year == roster.year and day.date.month == roster.month
        key = (roster.team_id, day.date)
        prev = best_by_key.get(key)
        if prev is not None and prev[0] and not is_owner:
            continue
        best_by_key[key] = (is_owner, dur)

    roster_q = db.session.query(DutyRoster.team_id, DutyRoster.year, DutyRoster.month)
    if team_id:
        roster_q = roster_q.filter(DutyRoster.team_id == team_id)
    roster_months = {(tid, y, m) for tid, y, m in roster_q.all()}

    return {k: v[1] for k, v in best_by_key.items()}, roster_months


def weekly_overtime_breakdown(
    user_id: int,
    start: date,
    end: date,
    *,
    team_id: int | None = None,
    team_ids: list[int] | None = None,
    include_unassigned: bool = False,
    weekly_hours_soll=_UNSET,
) -> list[dict]:
    """Wochenweise Aufschlüsselung von Ist, Wochen-Soll (historisch) und Überstunden.

    Pro ISO-Woche mit Zeiterfassung oder ÜA-Eintrag:
    ``Überstunden = Ist − (Wochen-Soll − Urlaubs-/Kranktage × Tages-Soll)``.
    Wochen ohne Einträge werden nicht gezählt (±0).
    """
    from sqlalchemy import or_

    q = DutyTimeEntry.query.filter(
        DutyTimeEntry.user_id == user_id,
        DutyTimeEntry.date >= start,
        DutyTimeEntry.date <= end,
    )
    if team_id is not None:
        q = q.filter(DutyTimeEntry.team_id == team_id)
    elif team_ids is not None:
        if team_ids and include_unassigned:
            q = q.filter(or_(DutyTimeEntry.team_id.in_(team_ids), DutyTimeEntry.team_id.is_(None)))
        elif team_ids:
            q = q.filter(DutyTimeEntry.team_id.in_(team_ids))
        elif include_unassigned:
            q = q.filter(DutyTimeEntry.team_id.is_(None))
        else:
            return []

    ist_by_week: dict[tuple[int, int], float] = {}
    ist_by_week_team_date: dict[tuple[int, int], dict[tuple[int | None, date], float]] = {}
    logged_dates_by_week: dict[tuple[int, int], set[date]] = {}
    credit_by_week_date: dict[tuple[int, int], dict[date, float]] = {}
    active_weeks: set[tuple[int, int]] = set()

    for e in q.all():
        iso = e.date.isocalendar()
        wk = (iso[0], iso[1])
        logged_dates_by_week.setdefault(wk, set()).add(e.date)
        if e.entry_type == TIME_ENTRY_WORK:
            active_weeks.add(wk)
            dur = e.duration_hours()
            ist_by_week[wk] = ist_by_week.get(wk, 0.0) + dur
            wk_td = ist_by_week_team_date.setdefault(wk, {})
            td_key = (e.team_id or team_id, e.date)
            wk_td[td_key] = wk_td.get(td_key, 0.0) + dur
        elif e.entry_type in (TIME_ENTRY_VACATION, TIME_ENTRY_SICK, TIME_ENTRY_HOLIDAY):
            active_weeks.add(wk)
            credit_by_week_date.setdefault(wk, {})[e.date] = 1.0

    # Urlaub / Krank / ÜA / geplante Schichten aus dem Dienstplan berücksichtigen (Owner-Plan bevorzugt)
    rq = (
        db.session.query(DutyRosterEntry, DutyRosterDay, DutyRoster)
        .join(DutyRosterDay, DutyRosterDay.id == DutyRosterEntry.day_id)
        .join(DutyRosterColumn, DutyRosterColumn.id == DutyRosterEntry.column_id)
        .join(DutyRoster, DutyRoster.id == DutyRosterDay.roster_id)
        .filter(
            DutyRosterColumn.user_id == user_id,
            DutyRosterDay.date >= start,
            DutyRosterDay.date <= end,
            DutyRosterEntry.entry_type.in_(
                (
                    ENTRY_TYPE_SHIFT,
                    ENTRY_TYPE_OVERTIME_REDUCTION,
                    ENTRY_TYPE_VACATION,
                    ENTRY_TYPE_SICK,
                    ENTRY_TYPE_HOLIDAY,
                )
            ),
        )
    )
    if team_id is not None:
        rq = rq.filter(DutyRoster.team_id == team_id)
    elif team_ids is not None:
        if team_ids:
            rq = rq.filter(DutyRoster.team_id.in_(team_ids))
        else:
            rq = None

    planned_shift_dates_by_week: dict[tuple[int, int], set[date]] = {}
    planned_shift_hours_by_team_date: dict[tuple[int, date], float] = {}
    ua_hours_by_week: dict[tuple[int, int], float] = {}
    roster_months: set[tuple[int, int, int]] = set()

    roster_m_q = db.session.query(DutyRoster.team_id, DutyRoster.year, DutyRoster.month)
    if team_id is not None:
        roster_m_q = roster_m_q.filter(DutyRoster.team_id == team_id)
    elif team_ids is not None:
        if team_ids:
            roster_m_q = roster_m_q.filter(DutyRoster.team_id.in_(team_ids))
        else:
            roster_m_q = None
    if roster_m_q is not None:
        roster_months = {(tid, y, m) for tid, y, m in roster_m_q.all()}

    if rq is not None:
        best_roster_entries: dict[tuple[int, date], tuple[bool, DutyRosterEntry]] = {}
        for entry, day, roster in rq.all():
            is_owner = day.date.year == roster.year and day.date.month == roster.month
            key = (roster.team_id, day.date)
            prev = best_roster_entries.get(key)
            if prev is not None and prev[0] and not is_owner:
                continue
            best_roster_entries[key] = (is_owner, entry)

        for (tid, d), (_is_owner, entry) in best_roster_entries.items():
            iso = d.isocalendar()
            wk = (iso[0], iso[1])
            if entry.entry_type == ENTRY_TYPE_OVERTIME_REDUCTION:
                active_weeks.add(wk)
                logged_dates_by_week.setdefault(wk, set()).add(d)
                ua_hours_by_week[wk] = ua_hours_by_week.get(wk, 0.0) + entry.overtime_reduction_hours()
            elif entry.entry_type == ENTRY_TYPE_SHIFT:
                dur = entry.duration_hours()
                if dur > 0:
                    planned_shift_dates_by_week.setdefault(wk, set()).add(d)
                    planned_shift_hours_by_team_date[(tid, d)] = dur

        for (_tid, d), (_is_owner, entry) in best_roster_entries.items():
            iso = d.isocalendar()
            wk = (iso[0], iso[1])
            if wk not in active_weeks:
                continue
            if entry.entry_type == ENTRY_TYPE_VACATION:
                val = entry.vacation_days_value()
                if val > 0:
                    logged_dates_by_week.setdefault(wk, set()).add(d)
                    wk_credits = credit_by_week_date.setdefault(wk, {})
                    if d not in wk_credits:
                        wk_credits[d] = min(1.0, val)
            elif entry.entry_type in (ENTRY_TYPE_SICK, ENTRY_TYPE_HOLIDAY):
                logged_dates_by_week.setdefault(wk, set()).add(d)
                wk_credits = credit_by_week_date.setdefault(wk, {})
                if d not in wk_credits:
                    wk_credits[d] = 1.0

    if not active_weeks:
        return []

    resolve_team_ids: list[int] = []
    if team_id is not None:
        resolve_team_ids = [team_id]
    elif team_ids:
        resolve_team_ids = list(team_ids)

    rows: list[dict] = []
    for iso_year, iso_week in sorted(active_weeks):
        week_start = date.fromisocalendar(iso_year, iso_week, 1)
        week_end = week_start + timedelta(days=6)
        week_ref = min(end, max(start, week_start + timedelta(days=3)))
        ist_hours = round(ist_by_week.get((iso_year, iso_week), 0.0), 2)
        credit_days = round(sum(credit_by_week_date.get((iso_year, iso_week), {}).values()), 2)

        if weekly_hours_soll is not _UNSET:
            base_soll = weekly_hours_soll
        elif resolve_team_ids:
            solls = [
                get_weekly_soll_for_date(tid, user_id, week_ref)
                for tid in resolve_team_ids
            ]
            valid_solls = [float(s) for s in solls if s is not None]
            base_soll = round(sum(valid_solls), 2) if valid_solls else None
        else:
            base_soll = None

        if base_soll is not None:
            daily = float(base_soll) / 5.0
            effective_soll = round(max(0.0, float(base_soll) - credit_days * daily), 2)
            raw_diff = round(ist_hours - effective_soll, 2)
            logged_dates = logged_dates_by_week.get((iso_year, iso_week), set())
            planned_dates = planned_shift_dates_by_week.get((iso_year, iso_week), set())
            if week_end > end:
                is_complete = False
            elif planned_dates:
                is_complete = planned_dates.issubset(logged_dates)
            else:
                is_complete = len(logged_dates) >= 5

            # Solange die Woche noch läuft/unvollständig ist: Zwischenstand gegen Dienstplan
            # (damit bereits entstandene Minus-/Plusstunden sofort sichtbar sind).
            # Am Ende der vollständigen Woche wird gegen das Wochen-Soll abgerechnet.
            if raw_diff < 0 and not is_complete:
                interim = 0.0
                for (tid, d), day_ist in ist_by_week_team_date.get((iso_year, iso_week), {}).items():
                    if tid is not None and (tid, d) in planned_shift_hours_by_team_date:
                        target = planned_shift_hours_by_team_date[(tid, d)]
                    elif tid is None:
                        matching = [
                            v for (_pt, pd), v in planned_shift_hours_by_team_date.items() if pd == d
                        ]
                        if matching:
                            target = sum(matching)
                        elif not roster_months:
                            target = daily
                        else:
                            target = 0.0
                    elif (tid, d.year, d.month) in roster_months:
                        target = 0.0
                    else:
                        target = daily
                    interim += day_ist - target
                interim -= ua_hours_by_week.get((iso_year, iso_week), 0.0)
                diff = round(interim, 2)
                is_pending = True
            else:
                diff = raw_diff
                is_pending = False
        else:
            effective_soll = None
            diff = None
            is_pending = False

        rows.append({
            'iso_year': iso_year,
            'iso_week': iso_week,
            'week_start': week_start,
            'week_end': week_end,
            'ist_hours': ist_hours,
            'base_soll_hours': base_soll,
            'soll_hours': effective_soll,
            'credit_days': credit_days,
            'overtime_hours': diff,
            'is_pending': is_pending,
        })
    return rows


def overtime_hours(
    user_id: int,
    weekly_hours_soll: float | None,
    start: date,
    end: date,
    team_id: int | None = None,
) -> float | None:
    """Überstunden wochenweise nach dem Wochen-Soll (Zeitkonto)."""
    if weekly_hours_soll is None:
        return None
    weeks = weekly_overtime_breakdown(
        user_id,
        start,
        end,
        team_id=team_id,
        weekly_hours_soll=weekly_hours_soll,
    )
    if not weeks:
        return 0.0
    vals = [w['overtime_hours'] for w in weeks if w['overtime_hours'] is not None]
    if not vals:
        return 0.0 if any(w.get('is_pending') for w in weeks) else None
    return round(sum(vals), 2)


def count_sick_days(
    user_id: int,
    year: int,
    *,
    team_id: int | None = None,
    team_ids: list[int] | None = None,
    include_unassigned: bool = False,
) -> int:
    """Anzahl eindeutiger Krankheitstage im Jahr (Zeiterfassung + Dienstplan, dedupliziert nach Datum)."""
    from sqlalchemy import or_

    year_start = date(int(year), 1, 1)
    year_end = date(int(year), 12, 31)
    sick_dates: set[date] = set()

    tq = DutyTimeEntry.query.filter(
        DutyTimeEntry.user_id == user_id,
        DutyTimeEntry.entry_type == TIME_ENTRY_SICK,
        DutyTimeEntry.date >= year_start,
        DutyTimeEntry.date <= year_end,
    )
    if team_id is not None:
        tq = tq.filter(DutyTimeEntry.team_id == team_id)
    elif team_ids is not None:
        if team_ids and include_unassigned:
            tq = tq.filter(or_(DutyTimeEntry.team_id.in_(team_ids), DutyTimeEntry.team_id.is_(None)))
        elif team_ids:
            tq = tq.filter(DutyTimeEntry.team_id.in_(team_ids))
        elif include_unassigned:
            tq = tq.filter(DutyTimeEntry.team_id.is_(None))
        else:
            tq = None
    if tq is not None:
        for e in tq.all():
            sick_dates.add(e.date)

    rq = (
        db.session.query(DutyRosterDay.date)
        .join(DutyRosterEntry, DutyRosterEntry.day_id == DutyRosterDay.id)
        .join(DutyRosterColumn, DutyRosterEntry.column_id == DutyRosterColumn.id)
        .join(DutyRoster, DutyRosterDay.roster_id == DutyRoster.id)
        .filter(
            DutyRosterColumn.user_id == user_id,
            DutyRosterEntry.entry_type == ENTRY_TYPE_SICK,
            DutyRosterDay.date >= year_start,
            DutyRosterDay.date <= year_end,
        )
    )
    if team_id is not None:
        rq = rq.filter(DutyRoster.team_id == team_id)
    elif team_ids is not None:
        if team_ids:
            rq = rq.filter(DutyRoster.team_id.in_(team_ids))
        else:
            rq = None
    if rq is not None:
        for (d,) in rq.all():
            sick_dates.add(d)

    return len(sick_dates)


def person_stats_for_team(
    team_id: int,
    user_id: int,
    ref_date: date | None = None,
    *,
    vacation_year: int | None = None,
    vacation_as_of: date | None = None,
) -> dict:
    """Stats shown next to a person in the team editor and private view."""
    ref = ref_date or date.today()
    # Current ISO week
    week_start = ref - timedelta(days=ref.weekday())
    week_end = week_start + timedelta(days=6)
    # Current month
    month_start = date(ref.year, ref.month, 1)
    month_end = date(ref.year, ref.month, monthrange(ref.year, ref.month)[1])
    # Year-to-date for overtime, full year for worked hours
    year_start = date(ref.year, 1, 1)
    year_end = date(ref.year, 12, 31)

    cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=user_id).first()
    weekly_soll = get_weekly_soll_for_date(team_id, user_id, ref, cfg=cfg)
    vac_year = int(vacation_year) if vacation_year is not None else ref.year
    vac = get_person_vacation_summary(
        team_id,
        user_id,
        vac_year,
        cfg=cfg,
        as_of=vacation_as_of or ref,
    )

    ot_summary = get_person_overtime_summary(
        team_id,
        user_id,
        ref.year,
        cfg=cfg,
        as_of=ref,
    )
    ot = ot_summary['total']
    adj = ot_summary['adjustment']
    ot_carryover = ot_summary['carryover']
    ot_earned = ot_summary['earned']

    return {
        'weekly_hours_soll': weekly_soll,
        'vacation_year': vac['year'],
        'vacation_days_remaining': vac['remaining'],
        'vacation_days_total': vac['total'],
        'vacation_days_carryover': vac['carryover'],
        'vacation_days_carryover_effective': vac['carryover_effective'],
        'vacation_days_carryover_expired': vac['carryover_expired'],
        'vacation_days_carryover_open': vac['carryover_open'],
        'vacation_carryover_is_expired': vac['carryover_is_expired'],
        'vacation_carryover_deadline': vac['carryover_deadline'],
        'vacation_days_available': vac['available'],
        'vacation_days_used': vac['used'],
        'available_for_roster': cfg.available_for_roster if cfg else True,
        'overtime_ytd': ot,
        'overtime_carryover': ot_carryover,
        'overtime_earned': ot_earned,
        'overtime_adjustment': adj,
        'sick_days_year': count_sick_days(user_id, ref.year, team_id=team_id),
        'ist_week': work_hours_ist(user_id, week_start, week_end, team_id=team_id),
        'ist_month': work_hours_ist(user_id, month_start, month_end, team_id=team_id),
        'ist_year': work_hours_ist(user_id, year_start, year_end, team_id=team_id),
        'ist_total': work_hours_ist(user_id, team_id=team_id),
    }


def private_overview_summary(
    user_id: int,
    visible_team_ids: list[int],
    overtime_blocks: list[dict],
    ref_date: date | None = None,
    *,
    is_team_filtered: bool = False,
) -> dict:
    """Aggregierte Übersicht für die Privat-Ansicht (Überstunden, Resturlaub, gearbeitete Stunden)."""
    ref = ref_date or date.today()
    month_start = date(ref.year, ref.month, 1)
    month_end = date(ref.year, ref.month, monthrange(ref.year, ref.month)[1])
    year_start = date(ref.year, 1, 1)
    year_end = date(ref.year, 12, 31)

    ot_values = [
        b['stats']['overtime_ytd']
        for b in overtime_blocks
        if b.get('stats') and b['stats'].get('overtime_ytd') is not None
    ]
    overtime_total = round(sum(ot_values), 2) if ot_values else None
    ot_carry_values = [
        float(b['stats'].get('overtime_carryover') or 0.0)
        for b in overtime_blocks
        if b.get('stats')
    ]
    overtime_carryover_total = round(sum(ot_carry_values), 2) if ot_carry_values else 0.0

    vac_rem_values = [
        b['stats']['vacation_days_remaining']
        for b in overtime_blocks
        if b.get('stats') and b['stats'].get('vacation_days_remaining') is not None
    ]
    vac_avail_values = [
        (
            b['stats']['vacation_days_available']
            if b['stats'].get('vacation_days_available') is not None
            else b['stats'].get('vacation_days_total')
        )
        for b in overtime_blocks
        if b.get('stats') and (
            b['stats'].get('vacation_days_available') is not None
            or b['stats'].get('vacation_days_total') is not None
        )
    ]
    vac_tot_values = [
        b['stats']['vacation_days_total']
        for b in overtime_blocks
        if b.get('stats') and b['stats'].get('vacation_days_total') is not None
    ]
    vac_carry_values = [
        float(b['stats'].get('vacation_days_carryover_effective', b['stats'].get('vacation_days_carryover')) or 0.0)
        for b in overtime_blocks
        if b.get('stats') and (
            b['stats'].get('vacation_days_available') is not None
            or b['stats'].get('vacation_days_total') is not None
        )
    ]
    vac_carry_expired_values = [
        float(b['stats'].get('vacation_days_carryover_expired') or 0.0)
        for b in overtime_blocks
        if b.get('stats')
    ]
    vac_carry_open_values = [
        float(b['stats'].get('vacation_days_carryover_open') or 0.0)
        for b in overtime_blocks
        if b.get('stats')
    ]
    active_deadlines = [
        b['stats']['vacation_carryover_deadline']
        for b in overtime_blocks
        if b.get('stats')
        and float(b['stats'].get('vacation_days_carryover_open') or 0.0) > 0.0
        and b['stats'].get('vacation_carryover_deadline') is not None
        and not b['stats'].get('vacation_carryover_is_expired')
    ]
    vac_used_values = [
        b['stats'].get('vacation_days_used', 0.0) or 0.0
        for b in overtime_blocks
        if b.get('stats') and (
            b['stats'].get('vacation_days_available') is not None
            or b['stats'].get('vacation_days_total') is not None
        )
    ]

    filter_kwargs = (
        {'team_ids': visible_team_ids, 'include_unassigned': True}
        if is_team_filtered
        else {}
    )

    return {
        'overtime_ytd': overtime_total,
        'overtime_carryover': overtime_carryover_total,
        'vacation_year': ref.year,
        'vacation_days_remaining': round(sum(vac_rem_values), 2) if vac_rem_values else None,
        'vacation_days_available': round(sum(vac_avail_values), 2) if vac_avail_values else None,
        'vacation_days_total': round(sum(vac_tot_values), 2) if vac_tot_values else None,
        'vacation_days_carryover': round(sum(vac_carry_values), 2) if vac_carry_values else 0.0,
        'vacation_days_carryover_expired': round(sum(vac_carry_expired_values), 2) if vac_carry_expired_values else 0.0,
        'vacation_days_carryover_open': round(sum(vac_carry_open_values), 2) if vac_carry_open_values else 0.0,
        'vacation_carryover_deadline': min(active_deadlines) if active_deadlines else None,
        'vacation_days_used': round(sum(vac_used_values), 2) if vac_used_values else None,
        'worked_total': work_hours_ist(user_id, **filter_kwargs),
        'worked_year': work_hours_ist(user_id, year_start, year_end, **filter_kwargs),
        'worked_month': work_hours_ist(user_id, month_start, month_end, **filter_kwargs),
        'sick_days_year': count_sick_days(user_id, ref.year, **filter_kwargs),
    }


def filter_days_by_view(days: list[DutyRosterDay], view: str, focus: date | None) -> list[DutyRosterDay]:
    focus = focus or date.today()
    if view == 'day':
        return [d for d in days if d.date == focus]
    if view == 'week':
        week = focus.isocalendar()[1]
        year = focus.isocalendar()[0]
        return [d for d in days if d.date.isocalendar()[0] == year and d.iso_week == week]
    return list(days)


def visible_columns(roster: DutyRoster) -> list[DutyRosterColumn]:
    return [c for c in roster.columns if c.show_in_plan]
