"""Analytics, strict-anonymity serialization, and CSV export helpers for surveys."""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
from collections import Counter
from statistics import median

from app.models.survey import SurveyQuestion


NUMERIC_TYPES = {'number', 'slider', 'rating_stars'}
CHOICE_TYPES = {'single_choice', 'multiple_choice', 'dropdown'}
_HEX_COLOR_RE = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')

PIE_COLORS = (
    '#3b82f6', '#8b5cf6', '#ec4899', '#f97316',
    '#eab308', '#22c55e', '#14b8a6', '#6366f1',
)


def is_survey_anonymous(survey) -> bool:
    """Return True when the survey enforces strict anonymity."""
    if survey is None:
        return False
    col_val = getattr(survey, 'is_anonymous', None)
    if col_val is not None:
        return bool(col_val)
    get_settings = getattr(survey, 'get_settings', None)
    if callable(get_settings):
        try:
            return bool(get_settings().get('is_anonymous', False))
        except Exception:
            pass
    return False


def _pie_segments(distribution: list[dict]) -> list[dict]:
    if not distribution:
        return []
    total = sum(item.get('count', 0) for item in distribution)
    if total <= 0:
        return []
    segments = []
    cursor = 0.0
    for idx, item in enumerate(distribution):
        share = 100 * item.get('count', 0) / total
        if share <= 0:
            continue
        start = cursor
        end = cursor + share
        color = item.get('color') or PIE_COLORS[idx % len(PIE_COLORS)]
        segments.append({
            **item,
            'color': color,
            'start_percent': round(start, 2),
            'end_percent': round(end, 2),
        })
        cursor = end
    if segments and cursor < 100:
        segments[-1]['end_percent'] = 100.0
    return segments


def _pie_gradient(segments: list[dict]) -> str:
    return ', '.join(
        f"{seg['color']} {seg['start_percent']}% {seg['end_percent']}%"
        for seg in segments
    )


def _answer_values(answers, question_id: int):
    for ans in answers:
        if ans.question_id == question_id:
            if ans.value_json is not None and ans.value_json != '':
                try:
                    parsed = json.loads(ans.value_json)
                    if parsed is not None:
                        return parsed
                except (TypeError, ValueError):
                    pass
            if ans.value_text is not None:
                return ans.value_text
            if ans.file_path:
                return ans.file_path
    return None


def _numeric_values(responses, question_id: int) -> list[float]:
    values = []
    for resp in responses:
        if resp.status != 'submitted':
            continue
        raw = _answer_values(resp.answers, question_id)
        if raw is None or raw == '':
            continue
        try:
            num = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(num):
            values.append(num)
    return values


def _format_num(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def _option_label_map(question: SurveyQuestion) -> dict[str, str]:
    cfg = question.get_config() if hasattr(question, 'get_config') else {}
    options = cfg.get('options', []) if isinstance(cfg, dict) else []
    mapping = {}
    if isinstance(options, list):
        for opt in options:
            if not isinstance(opt, dict):
                continue
            label = str(opt.get('label', '') or opt.get('id', ''))
            opt_id = str(opt.get('id', label))
            if opt_id:
                mapping[opt_id] = label or opt_id
            if label:
                mapping[label] = label
    return mapping


def _numeric_distribution(nums: list[float]) -> list[dict]:
    if not nums:
        return []
    total = len(nums)
    counts = Counter(nums)
    if len(counts) <= 8:
        distribution = []
        for idx, (val, cnt) in enumerate(sorted(counts.items(), key=lambda kv: kv[0])):
            formatted = _format_num(val)
            distribution.append({
                'value': formatted,
                'label': formatted,
                'count': cnt,
                'percent': round(100 * cnt / total, 1),
                'color': PIE_COLORS[idx % len(PIE_COLORS)],
            })
        return distribution

    lo = min(nums)
    hi = max(nums)
    if hi <= lo:
        formatted = _format_num(lo)
        return [{
            'value': formatted,
            'label': formatted,
            'count': total,
            'percent': 100.0,
            'color': PIE_COLORS[0],
        }]

    bucket_count = 6
    span = (hi - lo) / bucket_count
    buckets = [0] * bucket_count
    for val in nums:
        idx = int((val - lo) / span)
        if idx >= bucket_count:
            idx = bucket_count - 1
        buckets[idx] += 1

    distribution = []
    for idx, cnt in enumerate(buckets):
        if cnt <= 0:
            continue
        b_start = lo + idx * span
        b_end = lo + (idx + 1) * span if idx < bucket_count - 1 else hi
        label = f'{_format_num(b_start)} - {_format_num(b_end)}'
        distribution.append({
            'value': label,
            'label': label,
            'count': cnt,
            'percent': round(100 * cnt / total, 1),
            'color': PIE_COLORS[len(distribution) % len(PIE_COLORS)],
        })
    return distribution


def analyze_question(question: SurveyQuestion, responses, is_anonymous: bool = False) -> dict:
    responses_list = list(responses or [])
    submitted = [r for r in responses_list if r.status == 'submitted']
    qtype = question.question_type
    result = {
        'question_id': question.id,
        'label': question.label,
        'type': qtype,
        'response_count': len(submitted),
        'answered_count': 0,
        'distribution': [],
        'pie_segments': [],
        'pie_gradient': '',
    }

    if qtype in CHOICE_TYPES:
        counter = Counter()
        for resp in submitted:
            raw = _answer_values(resp.answers, question.id)
            if raw is None or raw == '' or raw == []:
                continue
            if isinstance(raw, list):
                items = [str(item) for item in raw if item is not None and str(item) != '']
                if not items:
                    continue
                result['answered_count'] += 1
                for item in items:
                    counter[item] += 1
            else:
                result['answered_count'] += 1
                counter[str(raw)] += 1

        total = sum(counter.values()) or 1
        option_labels = _option_label_map(question)
        distribution = []
        for idx, (key, count) in enumerate(counter.most_common()):
            label = option_labels.get(key, key)
            distribution.append({
                'value': key,
                'label': label,
                'count': count,
                'percent': round(100 * count / total, 1),
                'color': PIE_COLORS[idx % len(PIE_COLORS)],
            })
        segments = _pie_segments(distribution)
        result['distribution'] = distribution
        result['pie_segments'] = segments
        result['pie_gradient'] = _pie_gradient(segments)
        result['chart_type'] = 'bar' if qtype == 'multiple_choice' else 'pie'
        return result

    if qtype in NUMERIC_TYPES:
        nums = _numeric_values(submitted, question.id)
        result['answered_count'] = len(nums)
        if nums:
            result['average'] = round(sum(nums) / len(nums), 2)
            result['median'] = median(nums)
            result['min'] = min(nums)
            result['max'] = max(nums)

        if qtype == 'rating_stars':
            cfg = question.get_config() if hasattr(question, 'get_config') else {}
            try:
                max_stars = max(1, min(10, int((cfg or {}).get('max_stars') or 5)))
            except (TypeError, ValueError):
                max_stars = 5
            result['chart_type'] = 'stars_avg'
            result['max_stars'] = max_stars
            star_counts = Counter()
            for num in nums:
                bucket = max(1, min(max_stars, int(round(num))))
                star_counts[bucket] += 1
            total = len(nums)
            distribution = []
            for star in range(1, max_stars + 1):
                cnt = star_counts.get(star, 0)
                distribution.append({
                    'value': str(star),
                    'label': f'{star} ★',
                    'count': cnt,
                    'percent': round(100 * cnt / total, 1) if total else 0.0,
                    'color': PIE_COLORS[(star - 1) % len(PIE_COLORS)],
                })
            segments = _pie_segments(distribution)
            result['distribution'] = distribution
            result['pie_segments'] = segments
            result['pie_gradient'] = _pie_gradient(segments)
        else:
            result['chart_type'] = 'slider_avg' if qtype == 'slider' else 'numeric'
            distribution = _numeric_distribution(nums)
            segments = _pie_segments(distribution)
            result['distribution'] = distribution
            result['pie_segments'] = segments
            result['pie_gradient'] = _pie_gradient(segments)
        return result

    if qtype == 'file_upload':
        files = []
        for resp in submitted:
            for ans in resp.answers:
                if ans.question_id == question.id and ans.file_path:
                    result['answered_count'] += 1
                    stored_name = os.path.basename(str(ans.file_path).replace('\\', '/'))
                    label = stored_name if is_anonymous else (ans.value_text or stored_name)
                    files.append({
                        'response_id': resp.id,
                        'file_path': ans.file_path,
                        'label': label,
                    })
        result['files'] = files
        result['chart_type'] = 'files'
        return result

    if qtype == 'color':
        counter = Counter()
        colors_list = []
        for resp in submitted:
            raw = _answer_values(resp.answers, question.id)
            if raw is None:
                continue
            val = str(raw).strip()
            if not val:
                continue
            if _HEX_COLOR_RE.match(val):
                val = val.lower()
            result['answered_count'] += 1
            counter[val] += 1
            colors_list.append(val)
        total = sum(counter.values()) or 1
        distribution = []
        for idx, (val, cnt) in enumerate(counter.most_common()):
            swatch = val if _HEX_COLOR_RE.match(val) else PIE_COLORS[idx % len(PIE_COLORS)]
            distribution.append({
                'value': val,
                'label': val,
                'count': cnt,
                'percent': round(100 * cnt / total, 1),
                'color': swatch,
            })
        segments = _pie_segments(distribution)
        result['distribution'] = distribution
        result['pie_segments'] = segments
        result['pie_gradient'] = _pie_gradient(segments)
        result['text_answers'] = colors_list[:200]
        result['chart_type'] = 'color'
        return result

    # short_text, long_text, date, time, datetime, url, email, and any unknown fallback
    texts = []
    counter = Counter()
    for resp in submitted:
        raw = _answer_values(resp.answers, question.id)
        if raw is None or raw == '' or raw == []:
            continue
        if isinstance(raw, list):
            text_val = '; '.join(str(x) for x in raw if x is not None and str(x) != '')
        else:
            text_val = str(raw).strip()
        if not text_val:
            continue
        result['answered_count'] += 1
        texts.append(text_val)
        counter[text_val] += 1

    total = sum(counter.values()) or 1
    distribution = []
    for idx, (val, cnt) in enumerate(counter.most_common(10)):
        short_label = val if len(val) <= 60 else val[:57] + '...'
        distribution.append({
            'value': val,
            'label': short_label,
            'count': cnt,
            'percent': round(100 * cnt / total, 1),
            'color': PIE_COLORS[idx % len(PIE_COLORS)],
        })
    segments = _pie_segments(distribution)
    result['distribution'] = distribution
    result['pie_segments'] = segments
    result['pie_gradient'] = _pie_gradient(segments)
    result['text_answers'] = texts[:200]
    result['chart_type'] = 'text'
    return result


def build_survey_summary(survey, responses) -> dict:
    responses_list = list(responses or [])
    submitted = [r for r in responses_list if r.status == 'submitted']
    total_started = len(responses_list)
    total_submitted = len(submitted)
    completion_rate = round(100 * total_submitted / total_started, 1) if total_started else 0
    last_submitted = None
    if submitted:
        last_submitted = max((r.submitted_at for r in submitted if r.submitted_at), default=None)

    is_anon = is_survey_anonymous(survey)
    questions = survey.all_questions()
    question_stats = [analyze_question(q, responses_list, is_anonymous=is_anon) for q in questions]

    return {
        'total_started': total_started,
        'total_submitted': total_submitted,
        'completion_rate': completion_rate,
        'last_submitted': last_submitted,
        'is_anonymous': is_anon,
        'question_stats': question_stats,
    }


def _non_anonymous_attribution(response) -> dict:
    user = getattr(response, 'user', None)
    name = ''
    username = ''
    user_email = ''
    if user is not None:
        raw_display = getattr(user, 'display_name', None)
        if raw_display:
            name = str(raw_display).strip()
        if not name:
            first = (getattr(user, 'first_name', None) or '').strip()
            last = (getattr(user, 'last_name', None) or '').strip()
            name = f'{first} {last}'.strip()
        if not name:
            raw_full = getattr(user, 'full_name', None)
            if raw_full:
                name = str(raw_full).strip()
        raw_username = getattr(user, 'username', None) or getattr(user, 'guest_username', None)
        if raw_username:
            username = str(raw_username).strip()
        if not name and username:
            name = username
        raw_u_email = getattr(user, 'email', None)
        if raw_u_email:
            user_email = str(raw_u_email).strip()

    resp_email = (getattr(response, 'respondent_email', None) or '').strip()
    email = resp_email or user_email
    label = name or email or 'Gast'
    return {
        'user_id': getattr(response, 'user_id', None),
        'display_name': name or None,
        'username': username or None,
        'email': email or None,
        'label': label,
    }


def format_answer_display(question: SurveyQuestion, ans, is_anonymous: bool = False) -> tuple[object, str]:
    """Return (raw_value, human_readable_display_string) for a question answer."""
    if ans is None:
        return None, ''
    if getattr(ans, 'file_path', None):
        stored_name = os.path.basename(str(ans.file_path).replace('\\', '/'))
        label = stored_name if is_anonymous else (ans.value_text or stored_name)
        return ans.file_path, str(label)
    if is_anonymous and getattr(question, 'question_type', None) == 'file_upload':
        return None, ''

    raw = None
    if getattr(ans, 'value_json', None) not in (None, ''):
        try:
            raw = json.loads(ans.value_json)
        except (TypeError, ValueError):
            raw = ans.value_json
    if raw is None and getattr(ans, 'value_text', None) is not None:
        raw = ans.value_text
    if raw is None:
        return None, ''

    if question.question_type in CHOICE_TYPES:
        option_labels = _option_label_map(question)
        if isinstance(raw, list):
            labels = [option_labels.get(str(item), str(item)) for item in raw]
            return raw, ', '.join(labels)
        return raw, option_labels.get(str(raw), str(raw))

    if isinstance(raw, list):
        return raw, ', '.join(str(x) for x in raw)
    return raw, str(raw)


def build_response_detail_payload(survey, response, ordinal: int | None = None) -> dict:
    """Serialize one SurveyResponse with strict anonymity redaction."""
    is_anon = is_survey_anonymous(survey)
    questions = survey.all_questions()
    answer_map = {a.question_id: a for a in getattr(response, 'answers', []) or []}
    ordinal_val = ordinal if ordinal is not None else response.id

    answers_payload = []
    for q in questions:
        ans = answer_map.get(q.id)
        raw_val, display_val = format_answer_display(q, ans, is_anonymous=is_anon)
        answers_payload.append({
            'question_id': q.id,
            'question_label': q.label,
            'question_type': q.question_type,
            'value': raw_val,
            'display_value': display_val,
            'file_path': ans.file_path if ans and getattr(ans, 'file_path', None) else None,
        })

    payload = {
        'id': response.id,
        'survey_id': survey.id,
        'ordinal': ordinal_val,
        'status': response.status,
        'submitted_at': response.submitted_at.isoformat() if response.submitted_at else None,
        'is_anonymous': is_anon,
        'answers': answers_payload,
    }

    if is_anon:
        payload['respondent'] = None
        payload['respondent_label'] = f'Anonyme Antwort #{ordinal_val}'
    else:
        attrib = _non_anonymous_attribution(response)
        payload['respondent'] = attrib
        payload['respondent_label'] = attrib['label']

    return payload


def build_results_api_payload(survey, responses) -> dict:
    """Serialize full survey summary and submitted responses with strict anonymity."""
    responses_list = list(responses or [])
    is_anon = is_survey_anonymous(survey)
    summary = build_survey_summary(survey, responses_list)
    submitted = [r for r in responses_list if r.status == 'submitted']

    summary_payload = {
        'total_started': summary['total_started'],
        'total_submitted': summary['total_submitted'],
        'completion_rate': summary['completion_rate'],
        'last_submitted': summary['last_submitted'].isoformat() if summary['last_submitted'] else None,
        'is_anonymous': is_anon,
        'question_stats': summary['question_stats'],
    }

    responses_payload = [
        build_response_detail_payload(survey, resp, ordinal=idx)
        for idx, resp in enumerate(submitted, start=1)
    ]

    return {
        'survey_id': survey.id,
        'title': survey.title,
        'is_anonymous': is_anon,
        'summary': summary_payload,
        'responses': responses_payload,
    }


def export_responses_csv(survey, responses) -> str:
    """Return UTF-8 BOM CSV string for all submitted responses with strict anonymity."""
    from app.utils.upload_policy import sanitize_spreadsheet_cell

    is_anon = is_survey_anonymous(survey)
    questions = survey.all_questions()
    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_MINIMAL)

    if is_anon:
        headers = ['ID', 'Eingereicht am', 'Status']
    else:
        headers = ['ID', 'Teilnehmer', 'E-Mail', 'Eingereicht am', 'Status']
    headers.extend(sanitize_spreadsheet_cell(q.label) for q in questions)
    writer.writerow(headers)

    for resp in responses:
        if resp.status != 'submitted':
            continue
        submitted_str = resp.submitted_at.isoformat() if resp.submitted_at else ''
        if is_anon:
            row = [
                resp.id,
                submitted_str,
                sanitize_spreadsheet_cell(resp.status),
            ]
        else:
            attrib = _non_anonymous_attribution(resp)
            row = [
                resp.id,
                sanitize_spreadsheet_cell(attrib['label']),
                sanitize_spreadsheet_cell(attrib['email'] or ''),
                submitted_str,
                sanitize_spreadsheet_cell(resp.status),
            ]

        answer_map = {a.question_id: a for a in getattr(resp, 'answers', []) or []}
        for q in questions:
            ans = answer_map.get(q.id)
            raw_val, display_val = format_answer_display(q, ans, is_anonymous=is_anon)
            if isinstance(raw_val, list):
                option_labels = _option_label_map(q) if q.question_type in CHOICE_TYPES else {}
                cell_text = '; '.join(option_labels.get(str(x), str(x)) for x in raw_val)
                row.append(sanitize_spreadsheet_cell(cell_text))
            elif raw_val is not None:
                row.append(sanitize_spreadsheet_cell(display_val or str(raw_val)))
            else:
                row.append('')
        writer.writerow(row)

    return output.getvalue()
