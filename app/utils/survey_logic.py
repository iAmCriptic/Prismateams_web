"""Conditional logic evaluation and answer validation for surveys."""

from __future__ import annotations

from datetime import datetime
import math
import re
from typing import Any
from urllib.parse import urlparse


_HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_TIME_RE = re.compile(r'^\d{2}:\d{2}(:\d{2})?$')
_DATETIME_RE = re.compile(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$')


def _msg(key: str, fallback: str, **kwargs: Any) -> str:
    try:
        from app.utils.i18n import translate

        translated = translate(key, **kwargs)
        if translated and translated != key:
            return translated
    except Exception:
        pass
    try:
        return fallback.format(**kwargs) if kwargs else fallback
    except Exception:
        return fallback


def _normalize_answer(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    return value


def _answer_for_question(answers: dict, question_id: int) -> Any:
    key = str(question_id)
    if key in answers:
        return answers[key]
    if question_id in answers:
        return answers[question_id]
    return None


def _coerce_numeric(value: Any) -> float | None:
    if value is None or value == '' or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _coerce_temporal(value: Any) -> tuple[str, datetime] | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if _DATE_RE.match(text):
        try:
            return ('date', datetime.strptime(text, '%Y-%m-%d'))
        except ValueError:
            return None
    if _TIME_RE.match(text):
        fmt = '%H:%M:%S' if len(text) == 8 else '%H:%M'
        try:
            return ('time', datetime.strptime(text, fmt))
        except ValueError:
            return None
    if _DATETIME_RE.match(text):
        normalized = text.replace(' ', 'T')
        fmt = '%Y-%m-%dT%H:%M:%S' if len(normalized) == 19 else '%Y-%m-%dT%H:%M'
        try:
            return ('datetime', datetime.strptime(normalized, fmt))
        except ValueError:
            return None
    return None


def _scalar_equals(a: Any, b: Any) -> bool:
    sa = str(a)
    sb = str(b)
    if _HEX_COLOR_RE.match(sa) and _HEX_COLOR_RE.match(sb):
        return sa.lower() == sb.lower()
    return sa == sb


def evaluate_condition(operator: str, answer: Any, expected: Any) -> bool:
    answer = _normalize_answer(answer)
    if operator == 'is_empty':
        if answer is None:
            return True
        if isinstance(answer, (list, dict)) and not answer:
            return True
        return False
    if operator == 'is_not_empty':
        return not evaluate_condition('is_empty', answer, expected)

    if operator == 'equals':
        if answer is None:
            return False
        if isinstance(answer, list):
            return any(_scalar_equals(item, expected) for item in answer)
        return _scalar_equals(answer, expected)
    if operator == 'not_equals':
        return not evaluate_condition('equals', answer, expected)
    if operator == 'contains':
        if answer is None or expected is None:
            return False
        if isinstance(answer, list):
            return any(str(expected) in str(item) for item in answer)
        return str(expected) in str(answer)
    if operator == 'one_of':
        if answer is None:
            return False
        options = expected if isinstance(expected, list) else [expected]
        if isinstance(answer, list):
            return any(_scalar_equals(item, opt) for item in answer for opt in options)
        return any(_scalar_equals(answer, opt) for opt in options)
    if operator in ('greater_than', 'less_than'):
        a_num = _coerce_numeric(answer)
        e_num = _coerce_numeric(expected)
        if a_num is not None and e_num is not None:
            return a_num > e_num if operator == 'greater_than' else a_num < e_num
        a_temp = _coerce_temporal(answer)
        e_temp = _coerce_temporal(expected)
        if a_temp and e_temp and a_temp[0] == e_temp[0]:
            return a_temp[1] > e_temp[1] if operator == 'greater_than' else a_temp[1] < e_temp[1]
        return False
    return False


def evaluate_rules(survey, answers: dict | None = None) -> dict:
    """
    Evaluate logic rules for a survey.

    Returns dict with:
      - hidden_page_ids: set
      - hidden_question_ids: set
      - goto_page_map: {source_page_id: target_page_id}
      - skip_page_ids: set
    """
    answers = answers or {}
    hidden_pages: set[int] = set()
    hidden_questions: set[int] = set()
    goto_page_map: dict[int, int] = {}
    skip_pages: set[int] = set()

    question_page_map: dict[int, int] = {}
    for page in survey.pages or []:
        for question in page.questions or []:
            question_page_map[question.id] = page.id

    rules = sorted(survey.logic_rules or [], key=lambda r: r.rule_order)
    for rule in rules:
        answer = _answer_for_question(answers, rule.source_question_id)
        expected = rule.get_value()
        if not evaluate_condition(rule.operator, answer, expected):
            continue

        if rule.action == 'goto_page' and rule.target_page_id:
            source_page_id = None
            if rule.source_question and rule.source_question.page_id:
                source_page_id = rule.source_question.page_id
            elif rule.source_question_id in question_page_map:
                source_page_id = question_page_map[rule.source_question_id]
            if source_page_id:
                goto_page_map[source_page_id] = rule.target_page_id
        elif rule.action == 'skip_page' and rule.target_page_id:
            skip_pages.add(rule.target_page_id)
        elif rule.action == 'hide_question' and rule.target_question_id:
            hidden_questions.add(rule.target_question_id)
        elif rule.action == 'show_question' and rule.target_question_id:
            hidden_questions.discard(rule.target_question_id)

    return {
        'hidden_page_ids': hidden_pages | skip_pages,
        'hidden_question_ids': hidden_questions,
        'goto_page_map': goto_page_map,
        'skip_page_ids': skip_pages,
    }


def get_visible_pages(survey, answers: dict | None = None) -> list:
    """Return ordered visible pages based on logic rules."""
    answers = answers or {}
    logic = evaluate_rules(survey, answers)
    hidden = logic['hidden_page_ids']
    pages = [p for p in survey.pages if p.id not in hidden]
    return pages


def get_visible_questions(page, answers: dict | None = None, survey=None) -> list:
    """Return ordered visible questions on a page."""
    if survey is None and page.survey:
        survey = page.survey
    logic = evaluate_rules(survey, answers or {}) if survey else {'hidden_question_ids': set()}
    hidden = logic['hidden_question_ids']
    return [q for q in page.questions if q.id not in hidden]


def get_next_page_id(survey, current_page_id: int, answers: dict | None = None) -> int | None:
    """Determine next page after current_page_id respecting goto rules."""
    logic = evaluate_rules(survey, answers or {})
    goto = logic['goto_page_map']
    if current_page_id in goto:
        return goto[current_page_id]

    visible = get_visible_pages(survey, answers)
    page_ids = [p.id for p in visible]
    if current_page_id not in page_ids:
        return page_ids[0] if page_ids else None
    idx = page_ids.index(current_page_id)
    if idx + 1 < len(page_ids):
        return page_ids[idx + 1]
    return None


def build_logic_payload(survey) -> list[dict]:
    """Serialize logic rules for client-side evaluation."""
    payload = []
    for rule in survey.logic_rules or []:
        payload.append({
            'id': rule.id,
            'source_question_id': rule.source_question_id,
            'operator': rule.operator,
            'value': rule.get_value(),
            'action': rule.action,
            'target_page_id': rule.target_page_id,
            'target_question_id': rule.target_question_id,
            'rule_order': rule.rule_order,
        })
    return payload


def answers_from_request(form_data, files, questions) -> dict:
    """Parse answers from multipart/form request."""
    answers: dict[str, Any] = {}
    for question in questions:
        qid = str(question.id)
        qtype = question.question_type
        if qtype == 'multiple_choice':
            answers[qid] = form_data.getlist(f'q_{question.id}')
        elif qtype == 'file_upload':
            f = files.get(f'q_{question.id}')
            if f and f.filename:
                answers[qid] = f.filename
        else:
            val = form_data.get(f'q_{question.id}')
            if val is not None:
                answers[qid] = val
    return answers


def _allowed_option_values(question) -> set[str]:
    cfg = question.get_config() or {}
    options = cfg.get('options') or []
    allowed: set[str] = set()
    for opt in options:
        if isinstance(opt, dict):
            if opt.get('id') is not None and str(opt.get('id')).strip() != '':
                allowed.add(str(opt['id']).strip())
            if opt.get('label') is not None and str(opt.get('label')).strip() != '':
                allowed.add(str(opt['label']).strip())
        elif isinstance(opt, str) and opt.strip():
            allowed.add(opt.strip())
    return allowed


def _finite_float(value: Any, default: float) -> float:
    num = _coerce_numeric(value)
    return num if num is not None else default


def _parse_int_rating(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if re.match(r'^[+-]?\d+$', text):
            try:
                return int(text)
            except ValueError:
                return None
    return None


def _write_back_normalized(answers: dict, question_id: int, value: Any) -> None:
    key = str(question_id)
    if key in answers:
        answers[key] = value
    elif question_id in answers:
        answers[question_id] = value


def validate_submitted_answers(survey, answers: dict | None) -> tuple[bool, dict[int, str]]:
    """
    Validate and normalize submitted survey answers for visible pages & questions.

    Returns (is_valid, errors_by_question_id).
    """
    answers_dict = answers if isinstance(answers, dict) else {}
    logic = evaluate_rules(survey, answers_dict)
    hidden_pages = logic['hidden_page_ids']
    hidden_questions = logic['hidden_question_ids']

    errors: dict[int, str] = {}

    for page in survey.pages or []:
        if page.id in hidden_pages:
            continue
        for question in page.questions or []:
            if question.id in hidden_questions:
                continue

            qtype = question.question_type
            label = question.label or f'Frage {question.id}'
            raw = _answer_for_question(answers_dict, question.id)

            if qtype == 'multiple_choice':
                if raw is None or raw == '':
                    items: list[str] = []
                elif isinstance(raw, list):
                    items = [str(v).strip() for v in raw if v is not None and str(v).strip() != '']
                elif isinstance(raw, str):
                    stripped = raw.strip()
                    items = [stripped] if stripped else []
                else:
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_choice',
                        '„{label}“: Ungültige Auswahl.',
                        label=label,
                    )
                    continue

                if not items:
                    if question.is_required:
                        errors[question.id] = _msg(
                            'surveys.validation.required',
                            '„{label}“ ist erforderlich.',
                            label=label,
                        )
                    continue

                allowed = _allowed_option_values(question)
                if any(item not in allowed for item in items):
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_choice',
                        '„{label}“: Ungültige Auswahl.',
                        label=label,
                    )
                    continue
                _write_back_normalized(answers_dict, question.id, items)
                continue

            if raw is None:
                is_empty = True
                val_str = ''
            elif isinstance(raw, str):
                val_str = raw.strip()
                is_empty = val_str == ''
            elif isinstance(raw, (list, dict)):
                errors[question.id] = _msg(
                    'surveys.validation.invalid_value',
                    '„{label}“: Ungültiger Wert.',
                    label=label,
                )
                continue
            else:
                val_str = str(raw).strip()
                is_empty = val_str == ''

            if is_empty:
                if question.is_required:
                    errors[question.id] = _msg(
                        'surveys.validation.required',
                        '„{label}“ ist erforderlich.',
                        label=label,
                    )
                continue

            if qtype == 'number':
                num = _coerce_numeric(raw if not isinstance(raw, str) else val_str)
                if num is None:
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_number',
                        '„{label}“: Bitte eine gültige Zahl eingeben.',
                        label=label,
                    )
                elif isinstance(raw, str):
                    _write_back_normalized(answers_dict, question.id, val_str)

            elif qtype == 'slider':
                cfg = question.get_config() or {}
                min_val = _finite_float(cfg.get('min'), 0.0)
                max_val = _finite_float(cfg.get('max'), 100.0)
                if min_val > max_val:
                    min_val, max_val = max_val, min_val
                num = _coerce_numeric(raw if not isinstance(raw, str) else val_str)
                if num is None or num < min_val or num > max_val:
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_slider',
                        '„{label}“: Wert muss zwischen {min_val} und {max_val} liegen.',
                        label=label,
                        min_val=min_val,
                        max_val=max_val,
                    )
                elif isinstance(raw, str):
                    _write_back_normalized(answers_dict, question.id, val_str)

            elif qtype == 'rating_stars':
                cfg = question.get_config() or {}
                try:
                    max_stars = max(1, int(cfg.get('max_stars') or 5))
                except (TypeError, ValueError):
                    max_stars = 5
                rating = _parse_int_rating(raw if not isinstance(raw, str) else val_str)
                if rating is None or rating < 1 or rating > max_stars:
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_rating',
                        '„{label}“: Bewertung muss zwischen 1 und {max_stars} liegen.',
                        label=label,
                        max_stars=max_stars,
                    )
                elif isinstance(raw, str):
                    _write_back_normalized(answers_dict, question.id, str(rating))

            elif qtype in ('single_choice', 'dropdown'):
                allowed = _allowed_option_values(question)
                if val_str not in allowed:
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_choice',
                        '„{label}“: Ungültige Auswahl.',
                        label=label,
                    )
                elif isinstance(raw, str):
                    _write_back_normalized(answers_dict, question.id, val_str)

            elif qtype == 'email':
                if not _EMAIL_RE.match(val_str):
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_email',
                        '„{label}“: Bitte eine gültige E-Mail-Adresse eingeben.',
                        label=label,
                    )
                elif isinstance(raw, str):
                    _write_back_normalized(answers_dict, question.id, val_str)

            elif qtype == 'url':
                if any(ch.isspace() for ch in val_str):
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_url',
                        '„{label}“: Bitte eine gültige URL (http/https) eingeben.',
                        label=label,
                    )
                else:
                    parsed = urlparse(val_str)
                    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
                        errors[question.id] = _msg(
                            'surveys.validation.invalid_url',
                            '„{label}“: Bitte eine gültige URL (http/https) eingeben.',
                            label=label,
                        )
                    elif isinstance(raw, str):
                        _write_back_normalized(answers_dict, question.id, val_str)

            elif qtype == 'date':
                if not _DATE_RE.match(val_str):
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_date',
                        '„{label}“: Bitte ein gültiges Datum (JJJJ-MM-TT) eingeben.',
                        label=label,
                    )
                else:
                    try:
                        datetime.strptime(val_str, '%Y-%m-%d')
                    except ValueError:
                        errors[question.id] = _msg(
                            'surveys.validation.invalid_date',
                            '„{label}“: Bitte ein gültiges Datum (JJJJ-MM-TT) eingeben.',
                            label=label,
                        )
                    else:
                        if isinstance(raw, str):
                            _write_back_normalized(answers_dict, question.id, val_str)

            elif qtype == 'time':
                if not _TIME_RE.match(val_str):
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_time',
                        '„{label}“: Bitte eine gültige Uhrzeit (HH:MM) eingeben.',
                        label=label,
                    )
                else:
                    fmt = '%H:%M:%S' if len(val_str) == 8 else '%H:%M'
                    try:
                        datetime.strptime(val_str, fmt)
                    except ValueError:
                        errors[question.id] = _msg(
                            'surveys.validation.invalid_time',
                            '„{label}“: Bitte eine gültige Uhrzeit (HH:MM) eingeben.',
                            label=label,
                        )
                    else:
                        if isinstance(raw, str):
                            _write_back_normalized(answers_dict, question.id, val_str)

            elif qtype == 'datetime':
                if not _DATETIME_RE.match(val_str):
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_datetime',
                        '„{label}“: Bitte ein gültiges Datum mit Uhrzeit eingeben.',
                        label=label,
                    )
                else:
                    normalized_dt = val_str.replace(' ', 'T')
                    fmt = '%Y-%m-%dT%H:%M:%S' if len(normalized_dt) == 19 else '%Y-%m-%dT%H:%M'
                    try:
                        datetime.strptime(normalized_dt, fmt)
                    except ValueError:
                        errors[question.id] = _msg(
                            'surveys.validation.invalid_datetime',
                            '„{label}“: Bitte ein gültiges Datum mit Uhrzeit eingeben.',
                            label=label,
                        )
                    else:
                        if isinstance(raw, str):
                            _write_back_normalized(answers_dict, question.id, normalized_dt)

            elif qtype == 'color':
                if not _HEX_COLOR_RE.match(val_str):
                    errors[question.id] = _msg(
                        'surveys.validation.invalid_color',
                        '„{label}“: Bitte einen gültigen Farbwert (#RRGGBB) eingeben.',
                        label=label,
                    )
                elif isinstance(raw, str):
                    _write_back_normalized(answers_dict, question.id, val_str.lower())

            else:
                if isinstance(raw, str):
                    _write_back_normalized(answers_dict, question.id, val_str)

    return len(errors) == 0, errors


def validate_required_answers(survey, answers: dict) -> list[str]:
    """Return list of validation error messages for missing required fields."""
    errors = []
    for page in get_visible_pages(survey, answers):
        for question in get_visible_questions(page, answers, survey):
            if not question.is_required:
                continue
            val = _answer_for_question(answers, question.id)
            if val is None or val == '' or (isinstance(val, list) and not val):
                errors.append(question.label or f'Frage {question.id}')
    return errors
