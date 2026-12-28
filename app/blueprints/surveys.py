"""Survey module blueprint."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import shutil
import unicodedata
import uuid
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_login import current_user, login_required
from PIL import Image, UnidentifiedImageError
from sqlalchemy import or_
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename

from app import db, limiter
from app.models.survey import (
    DEFAULT_SURVEY_SETTINGS,
    SURVEY_LOGIC_ACTIONS,
    SURVEY_LOGIC_OPERATORS,
    SURVEY_QUESTION_TYPES,
    Survey,
    SurveyAnswer,
    SurveyEmailVerification,
    SurveyLogicRule,
    SurveyPage,
    SurveyQuestion,
    SurveyResponse,
    SurveyResponseLock,
    _parse_schedule_datetime,
)
from app.utils.access_control import has_module_access
from app.utils.bot_protection import get_template_context, validate_bot_protection
from app.utils.common import is_module_enabled, portal_now_naive
from app.utils.email_sender import generate_confirmation_code, render_and_send_portal_email
from app.utils.i18n import translate
from app.utils.list_pagination import paginate_list
from app.utils.module_visibility import (
    VALID_VISIBILITIES,
    accessible_query,
    apply_section_filter,
    apply_visibility_from_form,
    can_edit_item,
    can_view_item,
    parse_section_args,
    user_may_use_team,
    visibility_allowed,
    visibility_form_context,
    visibility_nav_context,
)
from app.utils.survey_analytics import (
    build_response_detail_payload,
    build_results_api_payload,
    build_survey_summary,
    export_responses_csv,
)
from app.utils.survey_logic import (
    answers_from_request,
    build_logic_payload,
    get_visible_pages,
    get_visible_questions,
    validate_submitted_answers,
)
from app.utils.survey_pdf import generate_survey_results_pdf

surveys_bp = Blueprint('surveys', __name__, url_prefix='/surveys')

ALLOWED_HEADER_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
MAX_HEADER_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
EMAIL_VERIFY_SESSION_KEY = 'survey_verified_{token}'
RESPONSE_SESSION_KEY = 'survey_response_{token}'
_HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')


class StructureValidationError(ValueError):
    """Validation error with explicit HTTP status code (400/403/409)."""

    def __init__(self, code: str, status_code: int = 400):
        super().__init__(code)
        self.status_code = status_code


def _has_surveys_module_access() -> bool:
    return (
        current_user.is_authenticated
        and is_module_enabled('module_surveys')
        and has_module_access(current_user, 'module_surveys')
    )


def _require_surveys_html_access(f):
    @wraps(f)
    @login_required
    def decorated(*args, **kwargs):
        if not is_module_enabled('module_surveys') or not has_module_access(current_user, 'module_surveys'):
            abort(403)
        return f(*args, **kwargs)

    return decorated


def _require_surveys_api_access(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify({'ok': False, 'error': 'auth_required'}), 401
        if not is_module_enabled('module_surveys') or not has_module_access(current_user, 'module_surveys'):
            return jsonify({'ok': False, 'error': 'denied'}), 403
        return f(*args, **kwargs)

    return decorated


def _get_survey_html(survey_id: int, require_edit: bool = False) -> Survey:
    survey = db.session.get(Survey, survey_id)
    if survey is None:
        abort(404)
    allowed = can_edit_item(current_user, survey, 'surveys') if require_edit else can_view_item(current_user, survey, 'surveys')
    if not allowed:
        abort(403)
    return survey


def _get_survey_api(survey_id: int, require_edit: bool = False):
    survey = db.session.get(Survey, survey_id)
    if survey is None:
        return None, (jsonify({'ok': False, 'error': 'not_found'}), 404)
    allowed = can_edit_item(current_user, survey, 'surveys') if require_edit else can_view_item(current_user, survey, 'surveys')
    if not allowed:
        return None, (jsonify({'ok': False, 'error': 'denied'}), 403)
    return survey, None


def _surveys_form_kwargs(survey=None):
    section, filter_team_id = parse_section_args('surveys', current_user)
    pre_section = section if section in ('private', 'public', 'team') else None
    ctx = visibility_form_context(
        'surveys',
        current_user,
        item=survey,
        preselect_section=pre_section,
        preselect_team_id=filter_team_id,
    )
    ctx.update(visibility_nav_context('surveys', current_user, section, filter_team_id))
    return ctx


def _sidebar_context():
    section, filter_team_id = parse_section_args('surveys', current_user)
    return visibility_nav_context('surveys', current_user, section, filter_team_id)


def _survey_bot_template_context(bot_context: str) -> dict:
    ctx = get_template_context()
    ctx['bot_context'] = bot_context
    return ctx


def _survey_by_public_token(token: str) -> Survey | None:
    if not token:
        return None
    survey = Survey.query.filter_by(public_token=token, is_publicly_fillable=True).first()
    if not survey:
        return None
    is_open, _ = survey.is_open_for_responses()
    if not is_open:
        return None
    return survey


def _build_fill_view_context(
    survey: Survey,
    page_arg=1,
    *,
    prefill_map: dict | None = None,
    field_errors: dict | None = None,
) -> dict:
    """Shared rendering context for public fill, internal fill, and editor preview."""
    settings = survey.get_settings()
    pages = get_visible_pages(survey, {})
    layout_mode = survey.layout_mode or 'scroll'
    try:
        current_page = int(page_arg) - 1
    except (TypeError, ValueError):
        current_page = 0

    if layout_mode == 'pages' and pages:
        current_page = max(0, min(current_page, len(pages) - 1))
        visible_pages = [pages[current_page]]
    else:
        visible_pages = pages
        current_page = 0

    page_ui = settings.get('page_ui') if isinstance(settings, dict) else {}
    if not isinstance(page_ui, dict):
        page_ui = {}

    pages_with_questions = []
    for page in visible_pages:
        p_ui = page_ui.get(str(page.id), {})
        if not isinstance(p_ui, dict):
            p_ui = {}
        pages_with_questions.append({
            'page': page,
            'questions': get_visible_questions(page, {}, survey),
            'show_title': bool(p_ui.get('show_title')),
            'show_description': bool(p_ui.get('show_description', bool(page.description))),
        })

    prefill = prefill_map or {}
    return {
        'survey': survey,
        'pages': visible_pages,
        'pages_with_questions': pages_with_questions,
        'all_pages': pages,
        'layout_mode': layout_mode,
        'current_page_index': current_page,
        'settings': settings,
        'logic_rules': build_logic_payload(survey),
        'prefill_map': prefill,
        'existing_answers': prefill,
        'field_errors': field_errors or {},
    }


def _normalize_email(email: str | None) -> str:
    return (email or '').strip().lower()


def _upload_dir(survey_id: int, response_id: int | None = None) -> str:
    base = os.path.join(current_app.config['UPLOAD_FOLDER'], 'surveys', str(survey_id))
    if response_id:
        base = os.path.join(base, str(response_id))
    os.makedirs(base, exist_ok=True)
    return base


def _safe_remove_header_file(survey_id: int, rel_path: str | None) -> None:
    if not rel_path:
        return
    survey_dir = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], 'surveys', str(survey_id)))
    candidate = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], rel_path))
    try:
        if os.path.commonpath([survey_dir, candidate]) == survey_dir and os.path.isfile(candidate):
            os.remove(candidate)
    except (OSError, ValueError):
        pass


def _save_header_image(survey: Survey, file) -> tuple[str | None, str | None]:
    """Validate and save header image; returns (relative_path, error_code)."""
    if not file or not file.filename:
        return None, 'invalid_file'
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if ext not in ALLOWED_HEADER_EXTENSIONS:
        return None, 'invalid_extension'

    file.seek(0, os.SEEK_END)
    size = file.tell()
    file.seek(0)
    if size <= 0 or size > MAX_HEADER_IMAGE_BYTES:
        return None, 'file_too_large'

    from app.utils.upload_scanner import scan_uploaded_file
    scan_res = scan_uploaded_file(file, file.filename, strict_content_match=True)
    if not scan_res.clean:
        return None, 'unsafe_file'

    file.seek(0)
    try:
        with Image.open(file) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        return None, 'invalid_image'

    file.seek(0)
    filename = secure_filename(f'header_{survey.id}_{uuid.uuid4().hex[:8]}.{ext}')
    path = os.path.join(_upload_dir(survey.id), filename)
    file.save(path)
    try:
        os.chmod(path, 0o644)
    except OSError:
        pass
    rel = os.path.join('surveys', str(survey.id), filename).replace('\\', '/')
    return rel, None


def _create_default_page(survey: Survey) -> SurveyPage:
    page = SurveyPage(survey_id=survey.id, title='Seite 1', page_order=0)
    db.session.add(page)
    db.session.flush()
    return page


def _survey_structure_payload(survey: Survey) -> dict:
    settings = survey.get_settings()
    page_ui = settings.get('page_ui') or {}
    if not isinstance(page_ui, dict):
        page_ui = {}
    pages = []
    for page in survey.pages:
        questions = []
        for q in page.questions:
            questions.append({
                'id': q.id,
                'question_type': q.question_type,
                'label': q.label,
                'description': q.description,
                'is_required': q.is_required,
                'question_order': q.question_order,
                'config': q.get_config(),
            })
        ui = page_ui.get(str(page.id), {})
        if not isinstance(ui, dict):
            ui = {}
        pages.append({
            'id': page.id,
            'title': page.title,
            'description': page.description,
            'page_order': page.page_order,
            'show_title': bool(ui.get('show_title')),
            'show_description': bool(ui.get('show_description', page.description)),
            'questions': questions,
        })

    public_url = None
    if survey.is_publicly_fillable and survey.public_token:
        public_url = url_for('surveys.public_fill', token=survey.public_token, _external=True)

    return {
        'id': survey.id,
        'title': survey.title,
        'description': survey.description,
        'header_image_path': survey.header_image_path,
        'layout_mode': survey.layout_mode,
        'is_active': bool(survey.is_active),
        'is_anonymous': bool(survey.is_anonymous),
        'has_submitted_responses': survey.has_submitted_responses(),
        'visibility': survey.visibility,
        'team_id': survey.team_id,
        'is_publicly_fillable': bool(survey.is_publicly_fillable),
        'public_token': survey.public_token,
        'public_url': public_url,
        'settings': settings,
        'pages': pages,
        'logic_rules': build_logic_payload(survey),
        'question_types': list(SURVEY_QUESTION_TYPES),
        'logic_operators': list(SURVEY_LOGIC_OPERATORS),
        'logic_actions': list(SURVEY_LOGIC_ACTIONS),
    }


def _is_finite_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _validate_question_config(qtype: str, cfg: dict) -> None:
    if qtype in ('single_choice', 'multiple_choice', 'dropdown'):
        opts = cfg.get('options')
        if not isinstance(opts, list) or len(opts) == 0:
            raise StructureValidationError('options_required', 400)
        seen_ids: set[str] = set()
        for opt in opts:
            if not isinstance(opt, dict):
                raise StructureValidationError('invalid_option', 400)
            label = opt.get('label')
            if not isinstance(label, str) or not label.strip() or len(label.strip()) > 255:
                raise StructureValidationError('invalid_option_label', 400)
            opt_id = opt.get('id')
            if not isinstance(opt_id, str) or not opt_id.strip() or opt_id in seen_ids:
                raise StructureValidationError('invalid_option_id', 400)
            seen_ids.add(opt_id)
    elif qtype == 'slider':
        s_min = cfg.get('min', 0)
        s_max = cfg.get('max', 100)
        s_step = cfg.get('step', 1)
        if not (_is_finite_number(s_min) and _is_finite_number(s_max) and _is_finite_number(s_step)):
            raise StructureValidationError('invalid_slider_config', 400)
        if float(s_min) >= float(s_max) or float(s_step) <= 0:
            raise StructureValidationError('invalid_slider_config', 400)
    elif qtype == 'rating_stars':
        max_stars = cfg.get('max_stars', 5)
        if not isinstance(max_stars, int) or isinstance(max_stars, bool) or not (1 <= max_stars <= 10):
            raise StructureValidationError('invalid_rating_config', 400)
    elif qtype == 'color':
        default_color = cfg.get('default_color')
        if default_color not in (None, ''):
            if not isinstance(default_color, str) or not _HEX_COLOR_RE.match(default_color.strip()):
                raise StructureValidationError('invalid_color_config', 400)


def _apply_structure(survey: Survey, data: dict) -> None:
    if not isinstance(data, dict):
        raise StructureValidationError('invalid_payload', 400)

    # 1. Anonymity immutability check (check early so partial/full payloads return 409 cleanly)
    cur_anon = bool(survey.is_anonymous)
    has_top_anon = 'is_anonymous' in data
    settings_in = data.get('settings')
    has_settings_anon = isinstance(settings_in, dict) and 'is_anonymous' in settings_in

    if has_top_anon and not isinstance(data['is_anonymous'], bool):
        raise StructureValidationError('invalid_is_anonymous', 400)
    if has_settings_anon and not isinstance(settings_in['is_anonymous'], bool):
        raise StructureValidationError('invalid_is_anonymous', 400)

    if has_top_anon and data['is_anonymous'] != cur_anon:
        requested_anon = data['is_anonymous']
    elif has_settings_anon and settings_in['is_anonymous'] != cur_anon:
        requested_anon = settings_in['is_anonymous']
    elif has_top_anon:
        requested_anon = data['is_anonymous']
    elif has_settings_anon:
        requested_anon = settings_in['is_anonymous']
    else:
        requested_anon = cur_anon

    if requested_anon != cur_anon:
        if survey.has_submitted_responses():
            raise StructureValidationError('anonymity_locked', 409)
        survey.is_anonymous = requested_anon

    # 2. Title & description
    if 'title' in data:
        raw_title = data.get('title')
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise StructureValidationError('title_required', 400)
        trimmed_title = raw_title.strip()
        if len(trimmed_title) > 255:
            raise StructureValidationError('title_too_long', 400)
        survey.title = trimmed_title
    elif not (survey.title or '').strip():
        raise StructureValidationError('title_required', 400)

    if 'description' in data:
        desc = data.get('description')
        if desc is not None and not isinstance(desc, str):
            raise StructureValidationError('invalid_description', 400)
        survey.description = desc

    # 3. Layout mode & active flag
    if 'layout_mode' in data:
        layout_mode = data.get('layout_mode')
        if layout_mode not in ('scroll', 'pages'):
            raise StructureValidationError('invalid_layout_mode', 400)
        survey.layout_mode = layout_mode
    elif survey.layout_mode not in ('scroll', 'pages'):
        survey.layout_mode = 'scroll'

    if 'is_active' in data:
        if not isinstance(data['is_active'], bool):
            raise StructureValidationError('invalid_is_active', 400)
        survey.is_active = data['is_active']

    # 4. Visibility & team_id validation
    if 'visibility' in data or 'team_id' in data:
        raw_vis = data.get('visibility') if 'visibility' in data else survey.visibility
        vis = raw_vis.strip().lower() if isinstance(raw_vis, str) else ''
        if vis not in VALID_VISIBILITIES:
            raise StructureValidationError('invalid_visibility', 400)
        if not visibility_allowed('surveys', vis, current_user):
            raise StructureValidationError('visibility_denied', 403)
        if vis == 'team':
            raw_tid = data.get('team_id') if 'team_id' in data else survey.team_id
            if raw_tid is None or raw_tid == '' or isinstance(raw_tid, bool):
                raise StructureValidationError('team_required', 400)
            try:
                tid = int(raw_tid)
            except (TypeError, ValueError):
                raise StructureValidationError('invalid_team_id', 400)
            if not user_may_use_team(current_user, 'surveys', tid):
                raise StructureValidationError('team_denied', 403)
            survey.visibility = vis
            survey.team_id = tid
        else:
            survey.visibility = vis
            survey.team_id = None

    # 5. Settings validation
    if 'settings' in data:
        if not isinstance(settings_in, dict):
            raise StructureValidationError('invalid_settings', 400)

        merged_settings = survey.get_settings()
        merged_settings.update(settings_in)

        theme_color = merged_settings.get('theme_color', '')
        if theme_color is None:
            theme_color = ''
        if not isinstance(theme_color, str):
            raise StructureValidationError('invalid_theme_color', 400)
        theme_color = theme_color.strip()
        if theme_color and not _HEX_COLOR_RE.match(theme_color):
            raise StructureValidationError('invalid_theme_color', 400)
        merged_settings['theme_color'] = theme_color.lower() if theme_color else ''

        starts_at = merged_settings.get('starts_at', '')
        ends_at = merged_settings.get('ends_at', '')
        if starts_at is None:
            starts_at = ''
        if ends_at is None:
            ends_at = ''
        if not isinstance(starts_at, str) or not isinstance(ends_at, str):
            raise StructureValidationError('invalid_schedule', 400)
        starts_at = starts_at.strip()
        ends_at = ends_at.strip()

        start_dt = _parse_schedule_datetime(starts_at, end_of_day=False) if starts_at else None
        end_dt = _parse_schedule_datetime(ends_at, end_of_day=True) if ends_at else None
        if starts_at and start_dt is None:
            raise StructureValidationError('invalid_starts_at', 400)
        if ends_at and end_dt is None:
            raise StructureValidationError('invalid_ends_at', 400)
        if start_dt is not None and end_dt is not None and end_dt < start_dt:
            raise StructureValidationError('invalid_schedule_range', 400)
        merged_settings['starts_at'] = starts_at
        merged_settings['ends_at'] = ends_at

        conf_msg = merged_settings.get('confirmation_message')
        if conf_msg is not None:
            if not isinstance(conf_msg, str):
                raise StructureValidationError('invalid_confirmation_message', 400)
            if len(conf_msg) > 1000:
                raise StructureValidationError('confirmation_message_too_long', 400)

        merged_settings['is_anonymous'] = bool(survey.is_anonymous)
        survey.set_settings(merged_settings)
    else:
        cur_settings = survey.get_settings()
        cur_settings['is_anonymous'] = bool(survey.is_anonymous)
        survey.set_settings(cur_settings)

    # 6. Pages & questions
    id_map: dict[int, int] = {}
    page_id_map: dict[int, int] = {}
    valid_page_ids: set[int] = set()
    valid_question_ids: set[int] = set()

    if 'pages' in data:
        pages_data = data.get('pages')
        if not isinstance(pages_data, list) or len(pages_data) == 0:
            raise StructureValidationError('pages_required', 400)

        existing_pages = {p.id: p for p in survey.pages}
        all_existing_questions = {q.id: q for p in survey.pages for q in p.questions}
        seen_page_ids: set[int] = set()
        seen_q_ids: set[int] = set()
        page_ui: dict[str, dict] = {}

        for idx, page_data in enumerate(pages_data):
            if not isinstance(page_data, dict):
                raise StructureValidationError('invalid_page', 400)

            raw_pid = page_data.get('id')
            page = None
            if raw_pid is not None:
                if isinstance(raw_pid, bool):
                    raise StructureValidationError('invalid_page_id', 400)
                try:
                    pid_int = int(raw_pid)
                except (TypeError, ValueError):
                    raise StructureValidationError('invalid_page_id', 400)
                if pid_int > 0:
                    page = existing_pages.get(pid_int)
                    if page is None:
                        raise StructureValidationError('invalid_page_id', 400)
            else:
                pid_int = None

            if page is None:
                page = SurveyPage(survey_id=survey.id)
                db.session.add(page)

            raw_ptitle = page_data.get('title')
            if raw_ptitle is not None and not isinstance(raw_ptitle, str):
                raise StructureValidationError('invalid_page_title', 400)
            ptitle = (raw_ptitle or '').strip() or f'Seite {idx + 1}'
            if len(ptitle) > 255:
                raise StructureValidationError('page_title_too_long', 400)

            pdesc = page_data.get('description')
            if pdesc is not None:
                if not isinstance(pdesc, str):
                    raise StructureValidationError('invalid_page_description', 400)
                if len(pdesc) > 2000:
                    raise StructureValidationError('page_description_too_long', 400)

            raw_porder = page_data.get('page_order', idx)
            if isinstance(raw_porder, bool):
                raise StructureValidationError('invalid_page_order', 400)
            try:
                porder = int(raw_porder)
            except (TypeError, ValueError):
                raise StructureValidationError('invalid_page_order', 400)

            page.title = ptitle
            page.description = pdesc
            page.page_order = porder
            db.session.flush()

            seen_page_ids.add(page.id)
            valid_page_ids.add(page.id)
            if pid_int is not None:
                page_id_map[pid_int] = page.id
            page_ui[str(page.id)] = {
                'show_title': bool(page_data.get('show_title')),
                'show_description': bool(page_data.get('show_description')),
            }

            q_list = page_data.get('questions')
            if q_list is None:
                q_list = []
            if not isinstance(q_list, list):
                raise StructureValidationError('invalid_questions', 400)

            for qidx, q_data in enumerate(q_list):
                if not isinstance(q_data, dict):
                    raise StructureValidationError('invalid_question', 400)

                raw_qid = q_data.get('id')
                question = None
                if raw_qid is not None:
                    if isinstance(raw_qid, bool):
                        raise StructureValidationError('invalid_question_id', 400)
                    try:
                        qid_int = int(raw_qid)
                    except (TypeError, ValueError):
                        raise StructureValidationError('invalid_question_id', 400)
                    if qid_int > 0:
                        question = all_existing_questions.get(qid_int)
                        if question is None:
                            raise StructureValidationError('invalid_question_id', 400)
                        question.page_id = page.id
                else:
                    qid_int = None

                if question is None:
                    question = SurveyQuestion(page_id=page.id)
                    db.session.add(question)

                qtype = q_data.get('question_type')
                if not isinstance(qtype, str) or qtype not in SURVEY_QUESTION_TYPES:
                    raise StructureValidationError('invalid_question_type', 400)

                qlabel = q_data.get('label')
                if not isinstance(qlabel, str) or not qlabel.strip():
                    raise StructureValidationError('question_label_required', 400)
                qlabel = qlabel.strip()
                if len(qlabel) > 500:
                    raise StructureValidationError('question_label_too_long', 400)

                qdesc = q_data.get('description')
                if qdesc is not None and not isinstance(qdesc, str):
                    raise StructureValidationError('invalid_question_description', 400)

                raw_qorder = q_data.get('question_order', qidx)
                if isinstance(raw_qorder, bool):
                    raise StructureValidationError('invalid_question_order', 400)
                try:
                    qorder = int(raw_qorder)
                except (TypeError, ValueError):
                    raise StructureValidationError('invalid_question_order', 400)

                cfg = q_data.get('config')
                if cfg is None:
                    cfg = {}
                if not isinstance(cfg, dict):
                    raise StructureValidationError('invalid_question_config', 400)
                _validate_question_config(qtype, cfg)

                question.question_type = qtype
                question.label = qlabel
                question.description = qdesc
                question.is_required = bool(q_data.get('is_required'))
                question.question_order = qorder
                question.set_config(cfg)
                db.session.flush()

                seen_q_ids.add(question.id)
                valid_question_ids.add(question.id)
                if qid_int is not None:
                    id_map[qid_int] = question.id

        for qid, question in all_existing_questions.items():
            if qid not in seen_q_ids:
                db.session.delete(question)
        db.session.flush()

        for pid, page in existing_pages.items():
            if pid not in seen_page_ids:
                db.session.delete(page)
        db.session.flush()

        settings = survey.get_settings()
        settings['page_ui'] = page_ui
        survey.set_settings(settings)
    else:
        if not survey.pages:
            _create_default_page(survey)
        valid_page_ids = {p.id for p in survey.pages}
        valid_question_ids = {q.id for p in survey.pages for q in p.questions}

    # 7. Logic rules (strict IDOR prevention: every ID must belong to THIS survey)
    if 'logic_rules' in data:
        rules_data = data.get('logic_rules')
        if rules_data is None:
            rules_data = []
        if not isinstance(rules_data, list):
            raise StructureValidationError('invalid_logic_rules', 400)

        def _resolve_owned_id(raw_val, mapping: dict[int, int], valid_set: set[int], err_code: str) -> int | None:
            if raw_val is None or raw_val == '':
                return None
            if isinstance(raw_val, bool):
                raise StructureValidationError(err_code, 400)
            try:
                val_int = int(raw_val)
            except (TypeError, ValueError):
                raise StructureValidationError(err_code, 400)
            if val_int in mapping:
                resolved = mapping[val_int]
            elif val_int > 0 and val_int in valid_set:
                resolved = val_int
            else:
                raise StructureValidationError(err_code, 400)
            if resolved not in valid_set:
                raise StructureValidationError(err_code, 400)
            return resolved

        existing_rules = {r.id: r for r in survey.logic_rules}
        seen_rule_ids: set[int] = set()

        for ridx, rule_data in enumerate(rules_data):
            if not isinstance(rule_data, dict):
                raise StructureValidationError('invalid_logic_rule', 400)

            raw_rid = rule_data.get('id')
            rule = None
            if raw_rid is not None:
                if isinstance(raw_rid, bool):
                    raise StructureValidationError('invalid_rule_id', 400)
                try:
                    rid_int = int(raw_rid)
                except (TypeError, ValueError):
                    raise StructureValidationError('invalid_rule_id', 400)
                if rid_int > 0:
                    rule = existing_rules.get(rid_int)
                    if rule is None:
                        raise StructureValidationError('invalid_rule_id', 400)

            if rule is None:
                rule = SurveyLogicRule(survey_id=survey.id)
                db.session.add(rule)

            op = rule_data.get('operator')
            if not isinstance(op, str) or op not in SURVEY_LOGIC_OPERATORS:
                raise StructureValidationError('invalid_logic_operator', 400)

            act = rule_data.get('action')
            if not isinstance(act, str) or act not in SURVEY_LOGIC_ACTIONS:
                raise StructureValidationError('invalid_logic_action', 400)

            src_q = _resolve_owned_id(
                rule_data.get('source_question_id'),
                id_map,
                valid_question_ids,
                'invalid_logic_source_question',
            )
            if not src_q:
                raise StructureValidationError('logic_source_question_required', 400)

            tgt_page = _resolve_owned_id(
                rule_data.get('target_page_id'),
                page_id_map,
                valid_page_ids,
                'invalid_logic_target_page',
            )
            tgt_q = _resolve_owned_id(
                rule_data.get('target_question_id'),
                id_map,
                valid_question_ids,
                'invalid_logic_target_question',
            )

            if act in ('goto_page', 'skip_page'):
                if not tgt_page:
                    raise StructureValidationError('invalid_logic_target_page', 400)
                tgt_q = None
            elif act in ('hide_question', 'show_question'):
                if not tgt_q:
                    raise StructureValidationError('invalid_logic_target_question', 400)
                tgt_page = None

            raw_rorder = rule_data.get('rule_order', ridx)
            if isinstance(raw_rorder, bool):
                raise StructureValidationError('invalid_rule_order', 400)
            try:
                rorder = int(raw_rorder)
            except (TypeError, ValueError):
                raise StructureValidationError('invalid_rule_order', 400)

            rule.source_question_id = src_q
            rule.operator = op
            rule.action = act
            rule.target_page_id = tgt_page
            rule.target_question_id = tgt_q
            rule.rule_order = rorder
            rule.set_value(rule_data.get('value'))
            db.session.flush()
            if rule.id:
                seen_rule_ids.add(rule.id)

        for rid, rule in existing_rules.items():
            if rid not in seen_rule_ids:
                db.session.delete(rule)


def _check_email_lock(survey: Survey, email: str) -> bool:
    settings = survey.get_settings()
    if not settings.get('one_response_per_email'):
        return False
    normalized = _normalize_email(email)
    if not normalized:
        return False
    return SurveyResponseLock.query.filter_by(survey_id=survey.id, email_normalized=normalized).first() is not None


def _check_user_lock(survey: Survey, user_id: int) -> bool:
    settings = survey.get_settings()
    if not settings.get('one_response_per_user'):
        return False
    if SurveyResponseLock.query.filter_by(survey_id=survey.id, email_normalized=f'user:{user_id}').first():
        return True
    if not survey.is_anonymous:
        return (
            SurveyResponse.query.filter_by(
                survey_id=survey.id,
                user_id=user_id,
                status='submitted',
            ).first()
            is not None
        )
    return False


def _verified_email_for_survey(token: str) -> str | None:
    return session.get(EMAIL_VERIFY_SESSION_KEY.format(token=token))


def _session_bound_response(survey: Survey, scope_key: str, *, allow_submitted: bool) -> SurveyResponse | None:
    """Resolve response bound to the current session, enforcing ownership."""
    raw = session.get(RESPONSE_SESSION_KEY.format(token=scope_key))
    if not raw:
        return None
    resp_id = None
    resp_token = None
    if isinstance(raw, dict):
        resp_id = raw.get('id')
        resp_token = raw.get('token')
    elif isinstance(raw, int):
        resp_id = raw

    if not resp_id:
        return None

    resp = SurveyResponse.query.filter_by(id=resp_id, survey_id=survey.id).first()
    if not resp:
        return None

    if resp.status == 'submitted':
        if not allow_submitted:
            return None
        # Require cryptographic token match in session (or authenticated user ownership for non-anonymous)
        token_ok = bool(resp_token and resp.public_token and hmac.compare_digest(str(resp_token), str(resp.public_token)))
        user_ok = (
            not survey.is_anonymous
            and current_user.is_authenticated
            and resp.user_id == current_user.id
        )
        if not (token_ok or user_ok):
            return None
    return resp


def _get_or_create_draft_response(survey: Survey, scope_key: str, *, allow_edit: bool = False) -> SurveyResponse:
    existing = _session_bound_response(survey, scope_key, allow_submitted=allow_edit)
    if existing:
        return existing

    resp = SurveyResponse(survey_id=survey.id, status='draft')
    resp.ensure_public_token()
    db.session.add(resp)
    db.session.commit()
    session[RESPONSE_SESSION_KEY.format(token=scope_key)] = {
        'id': resp.id,
        'token': resp.public_token,
    }
    return resp


def _prefill_from_response(resp: SurveyResponse | None) -> dict:
    if not resp:
        return {}
    prefill: dict[str, object] = {}
    for ans in resp.answers or []:
        qid = str(ans.question_id)
        if ans.value_json not in (None, ''):
            prefill[qid] = ans.get_value_json()
        elif ans.value_text is not None:
            prefill[qid] = ans.value_text
    return prefill


def _save_submission_answers(
    survey: Survey,
    resp: SurveyResponse,
    all_questions: list[SurveyQuestion],
    answers: dict,
) -> tuple[bool, str | None]:
    """Persist validated answers & uploaded files onto resp. Returns (ok, error_message)."""
    existing_answers_by_qid = {
        a.question_id: a
        for a in SurveyAnswer.query.filter_by(response_id=resp.id).all()
    }

    for question in all_questions:
        qid = str(question.id)
        val = answers.get(qid)
        ans = existing_answers_by_qid.get(question.id)
        if not ans:
            ans = SurveyAnswer(response_id=resp.id, question_id=question.id)
            db.session.add(ans)
            existing_answers_by_qid[question.id] = ans

        if question.question_type == 'file_upload':
            f = request.files.get(f'q_{question.id}')
            if f and f.filename:
                from app.utils.upload_policy import sanitize_survey_allowed_extensions, upload_extension
                from app.utils.upload_scanner import scan_uploaded_file

                ext = upload_extension(f.filename)
                cfg = question.get_config()
                allowed = sanitize_survey_allowed_extensions(cfg.get('allowed_extensions'))
                if not ext or ext not in allowed:
                    return False, f'Dateityp für „{f.filename}“ ist nicht erlaubt.'

                f.seek(0, os.SEEK_END)
                fsize = f.tell()
                f.seek(0)
                if fsize > 50 * 1024 * 1024:
                    return False, f'Datei „{f.filename}“ überschreitet die maximale Größe (50 MB).'

                scan_res = scan_uploaded_file(f, f.filename, strict_content_match=True)
                if not scan_res.clean:
                    return False, scan_res.reason or 'Die Datei wurde aus Sicherheitsgründen abgelehnt.'

                fname = secure_filename(f'{question.id}_{uuid.uuid4().hex[:8]}.{ext}')
                dest = _upload_dir(survey.id, resp.id)
                fpath = os.path.join(dest, fname)
                f.save(fpath)
                try:
                    os.chmod(fpath, 0o644)
                except OSError:
                    pass
                rel = os.path.join('surveys', str(survey.id), str(resp.id), fname).replace('\\', '/')
                ans.file_path = rel
                ans.value_text = secure_filename(f.filename) or fname
        elif question.question_type == 'multiple_choice':
            ans.set_value_json(val if isinstance(val, list) else ([val] if val else []))
            ans.value_text = None
        else:
            ans.value_text = str(val) if val is not None else None
            ans.value_json = None

    return True, None


def _load_survey_responses(survey: Survey, *, submitted_only: bool = False) -> list[SurveyResponse]:
    query = SurveyResponse.query.options(selectinload(SurveyResponse.answers))
    if not survey.is_anonymous:
        query = query.options(selectinload(SurveyResponse.user))
    query = query.filter_by(survey_id=survey.id)
    if submitted_only:
        query = query.filter_by(status='submitted')
    return query.order_by(SurveyResponse.created_at.desc()).all()


def _content_disposition_attachment(title: str | None, survey_id: int, ext: str, suffix: str = '') -> str:
    raw_base = (title or f'survey_{survey_id}').strip()
    if suffix:
        raw_base = f'{raw_base}_{suffix}'
    # Strip path separators / control chars for UTF-8 filename*
    clean_utf8 = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', raw_base).strip(' ._') or f'survey_{survey_id}'
    utf8_filename = f'{clean_utf8}.{ext}'

    ascii_norm = unicodedata.normalize('NFKD', clean_utf8).encode('ascii', 'ignore').decode('ascii')
    ascii_safe = re.sub(r'[^A-Za-z0-9._-]+', '_', ascii_norm).strip('._') or f'survey_{survey_id}'
    ascii_filename = f'{ascii_safe}.{ext}'

    quoted_utf8 = quote(utf8_filename, safe='')
    return f'attachment; filename="{ascii_filename}"; filename*=UTF-8\'\'{quoted_utf8}'


# --- Internal routes ---

@surveys_bp.route('/')
@_require_surveys_html_access
def index():
    search_query = (request.args.get('q') or '').strip()
    section, filter_team_id = parse_section_args('surveys', current_user)
    query = accessible_query(current_user, Survey, 'surveys')
    if section in ('private', 'team', 'public'):
        query = apply_section_filter(query, Survey, section, filter_team_id)

    if search_query:
        like = f'%{search_query}%'
        query = query.filter(or_(Survey.title.ilike(like), Survey.description.ilike(like)))

    surveys, pagination = paginate_list(query.order_by(Survey.updated_at.desc()))
    ctx = _sidebar_context()
    return render_template(
        'surveys/index.html',
        surveys=surveys,
        search_query=search_query,
        list_page=pagination.page,
        list_has_more=pagination.has_next,
        **ctx,
    )


@surveys_bp.route('/create', methods=['GET', 'POST'])
@_require_surveys_html_access
def create():
    form_kwargs = _surveys_form_kwargs()
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        is_anonymous = request.form.get('is_anonymous') in ('1', 'true', 'on', 'yes')
        if not title:
            flash(translate('surveys.create.title_required'), 'danger')
            return render_template(
                'surveys/create.html',
                title=request.form.get('title', ''),
                is_anonymous=is_anonymous,
                **form_kwargs,
            )

        survey = Survey(
            title=title[:255],
            created_by=current_user.id,
            is_anonymous=is_anonymous,
        )
        apply_visibility_from_form(survey, 'surveys', current_user)
        settings = dict(DEFAULT_SURVEY_SETTINGS)
        settings['is_anonymous'] = is_anonymous
        survey.set_settings(settings)
        survey.ensure_public_token()
        db.session.add(survey)
        db.session.flush()
        _create_default_page(survey)
        db.session.commit()
        try:
            from app.utils.notifications import send_survey_notification
            send_survey_notification(survey, event_kind='new')
        except Exception:
            current_app.logger.exception('Survey new notification failed')
        flash(translate('surveys.flash.created'), 'success')
        return redirect(url_for('surveys.edit', survey_id=survey.id))

    return render_template('surveys/create.html', title='', is_anonymous=False, **form_kwargs)


@surveys_bp.route('/<int:survey_id>')
@_require_surveys_html_access
def open_survey(survey_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    if can_edit_item(current_user, survey, 'surveys'):
        return redirect(url_for('surveys.edit', survey_id=survey.id))
    return redirect(url_for('surveys.results', survey_id=survey.id))


@surveys_bp.route('/<int:survey_id>/edit')
@_require_surveys_html_access
def edit(survey_id):
    survey = _get_survey_html(survey_id, require_edit=True)
    if not survey.pages:
        _create_default_page(survey)
        db.session.commit()
    public_url = None
    if survey.is_publicly_fillable and survey.public_token:
        public_url = url_for('surveys.public_fill', token=survey.public_token, _external=True)
    return render_template(
        'surveys/edit.html',
        survey=survey,
        structure_json=json.dumps(_survey_structure_payload(survey)),
        public_url=public_url,
        preview_url=url_for('surveys.preview', survey_id=survey.id),
        **_sidebar_context(),
    )


@surveys_bp.route('/<int:survey_id>/preview')
@_require_surveys_html_access
def preview(survey_id):
    survey = _get_survey_html(survey_id, require_edit=True)
    ctx = _build_fill_view_context(survey, request.args.get('page', 1))
    header_image_url = None
    if survey.header_image_path:
        header_image_url = url_for('surveys.header_image_view', survey_id=survey.id)
    return render_template(
        'surveys/public/fill.html',
        is_preview=True,
        preview_back_url=url_for('surveys.edit', survey_id=survey.id),
        header_image_url=header_image_url,
        form_action=None,
        internal_fill=True,
        token=None,
        draft=None,
        **ctx,
    )


@surveys_bp.route('/<int:survey_id>/fill', methods=['GET', 'POST'])
@_require_surveys_html_access
def fill(survey_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    is_open, _ = survey.is_open_for_responses()
    if not is_open:
        flash(translate('surveys.public.not_found'), 'danger')
        return render_template('surveys/public/not_found.html'), 404

    settings = survey.get_settings()
    allow_edit = bool(settings.get('allow_edit_response'))
    scope_key = f'internal_{survey.id}_{current_user.id}'
    header_image_url = (
        url_for('surveys.header_image_view', survey_id=survey.id)
        if survey.header_image_path
        else None
    )
    form_action = url_for('surveys.fill', survey_id=survey.id)

    if _check_user_lock(survey, current_user.id) and not allow_edit:
        return render_template('surveys/public/already_submitted.html', survey=survey)

    if request.method == 'GET':
        draft = _get_or_create_draft_response(survey, scope_key, allow_edit=allow_edit)
        if not survey.is_anonymous and draft.user_id is None:
            draft.user_id = current_user.id
            if not draft.respondent_email and getattr(current_user, 'email', None):
                draft.respondent_email = current_user.email
            db.session.commit()
        prefill = _prefill_from_response(draft) if (allow_edit and draft.status == 'submitted') else {}
        ctx = _build_fill_view_context(survey, request.args.get('page', 1), prefill_map=prefill)
        return render_template(
            'surveys/public/fill.html',
            token=None,
            draft=draft,
            is_preview=False,
            preview_back_url=None,
            header_image_url=header_image_url,
            form_action=form_action,
            internal_fill=True,
            **ctx,
        )

    # POST internal fill submission
    all_questions = survey.all_questions()
    answers = answers_from_request(request.form, request.files, all_questions)
    is_valid, field_errors = validate_submitted_answers(survey, answers)
    if not is_valid:
        for err_msg in field_errors.values():
            flash(err_msg, 'danger')
        ctx = _build_fill_view_context(
            survey,
            request.args.get('page', 1),
            prefill_map=answers,
            field_errors=field_errors,
        )
        return (
            render_template(
                'surveys/public/fill.html',
                token=None,
                draft=None,
                is_preview=False,
                preview_back_url=None,
                header_image_url=header_image_url,
                form_action=form_action,
                internal_fill=True,
                **ctx,
            ),
            400,
        )

    resp = _get_or_create_draft_response(survey, scope_key, allow_edit=allow_edit)
    ok_files, file_err = _save_submission_answers(survey, resp, all_questions, answers)
    if not ok_files:
        db.session.rollback()
        flash(file_err or translate('surveys.public.required_missing', fields=''), 'danger')
        ctx = _build_fill_view_context(
            survey,
            request.args.get('page', 1),
            prefill_map=answers,
            field_errors={},
        )
        return (
            render_template(
                'surveys/public/fill.html',
                token=None,
                draft=None,
                is_preview=False,
                preview_back_url=None,
                header_image_url=header_image_url,
                form_action=form_action,
                internal_fill=True,
                **ctx,
            ),
            400,
        )

    resp.status = 'submitted'
    resp.submitted_at = portal_now_naive()
    resp.ensure_public_token()

    if survey.is_anonymous:
        resp.user_id = None
        resp.respondent_email = None
        resp.email_verified_at = None
        resp.ip_hash = None
    else:
        resp.user_id = current_user.id
        if getattr(current_user, 'email', None):
            resp.respondent_email = current_user.email
        client_ip = request.headers.get('X-Forwarded-For', request.remote_addr) or ''
        resp.ip_hash = hashlib.sha256(client_ip.encode()).hexdigest()[:32]

    if settings.get('one_response_per_user'):
        lock_key = f'user:{current_user.id}'
        lock = SurveyResponseLock.query.filter_by(survey_id=survey.id, email_normalized=lock_key).first()
        if not lock:
            db.session.add(
                SurveyResponseLock(
                    survey_id=survey.id,
                    email_normalized=lock_key,
                    response_id=None if survey.is_anonymous else resp.id,
                )
            )

    db.session.commit()
    try:
        from app.utils.notifications import send_survey_notification
        send_survey_notification(survey, event_kind='response')
    except Exception:
        current_app.logger.exception('Survey response notification failed')

    session_key = RESPONSE_SESSION_KEY.format(token=scope_key)
    if allow_edit:
        session[session_key] = {'id': resp.id, 'token': resp.public_token}
    else:
        session.pop(session_key, None)

    return render_template(
        'surveys/public/done.html',
        survey=survey,
        token=None,
        settings=settings,
        response_token=resp.public_token,
        internal_fill=True,
    )


@surveys_bp.route('/<int:survey_id>/api/structure', methods=['GET', 'POST'])
@_require_surveys_api_access
def api_structure(survey_id):
    survey, denied = _get_survey_api(survey_id, require_edit=True)
    if denied:
        return denied
    if request.method == 'GET':
        return jsonify(_survey_structure_payload(survey))

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'ok': False, 'error': 'invalid_payload'}), 400
    try:
        _apply_structure(survey, data)
        db.session.commit()
        return jsonify({'ok': True, 'structure': _survey_structure_payload(survey)})
    except StructureValidationError as exc:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(exc)}), exc.status_code
    except Exception as exc:
        db.session.rollback()
        current_app.logger.exception('Survey structure save failed')
        return jsonify({'ok': False, 'error': str(exc)}), 400


@surveys_bp.route('/<int:survey_id>/header-image', methods=['POST'])
@_require_surveys_api_access
def header_image(survey_id):
    survey, denied = _get_survey_api(survey_id, require_edit=True)
    if denied:
        return denied
    file = request.files.get('header_image')
    old_path = survey.header_image_path
    rel, err_code = _save_header_image(survey, file)
    if not rel:
        return jsonify({'ok': False, 'error': err_code or 'invalid_file'}), 400
    survey.header_image_path = rel
    db.session.commit()
    if old_path and old_path != rel:
        _safe_remove_header_file(survey.id, old_path)
    return jsonify({
        'ok': True,
        'header_image_path': rel,
        'url': url_for('surveys.header_image_view', survey_id=survey.id),
    })


@surveys_bp.route('/<int:survey_id>/header-image/view')
@_require_surveys_html_access
def header_image_view(survey_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    if not survey.header_image_path:
        return redirect(url_for('static', filename='img/placeholder.png'))
    base_dir = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], 'surveys', str(survey.id)))
    filename = os.path.basename(survey.header_image_path)
    full_path = os.path.realpath(os.path.join(base_dir, filename))
    if os.path.commonpath([base_dir, full_path]) != base_dir or not os.path.isfile(full_path):
        abort(404)
    resp = send_from_directory(base_dir, filename)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@surveys_bp.route('/<int:survey_id>/toggle-public-fill', methods=['POST'])
@_require_surveys_api_access
def toggle_public_fill(survey_id):
    survey, denied = _get_survey_api(survey_id, require_edit=True)
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    if 'enabled' in data:
        survey.is_publicly_fillable = bool(data['enabled'])
    else:
        survey.is_publicly_fillable = not survey.is_publicly_fillable
    survey.ensure_public_token()
    db.session.commit()
    public_url = (
        url_for('surveys.public_fill', token=survey.public_token, _external=True)
        if survey.is_publicly_fillable
        else None
    )
    return jsonify({
        'ok': True,
        'is_publicly_fillable': survey.is_publicly_fillable,
        'public_url': public_url,
    })


@surveys_bp.route('/<int:survey_id>/toggle-active', methods=['POST'])
@_require_surveys_api_access
def toggle_active(survey_id):
    survey, denied = _get_survey_api(survey_id, require_edit=True)
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    if 'is_active' in data:
        survey.is_active = bool(data['is_active'])
    elif 'enabled' in data:
        survey.is_active = bool(data['enabled'])
    else:
        survey.is_active = not survey.is_active
    db.session.commit()
    return jsonify({'ok': True, 'is_active': bool(survey.is_active)})


@surveys_bp.route('/<int:survey_id>/delete', methods=['POST'])
@_require_surveys_html_access
def delete(survey_id):
    survey = _get_survey_html(survey_id, require_edit=True)
    db.session.delete(survey)
    db.session.commit()
    upload_root = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], 'surveys'))
    survey_dir = os.path.realpath(os.path.join(upload_root, str(survey_id)))
    try:
        if os.path.commonpath([upload_root, survey_dir]) == upload_root and os.path.isdir(survey_dir):
            shutil.rmtree(survey_dir, ignore_errors=True)
    except (OSError, ValueError):
        pass
    flash(translate('surveys.flash.deleted'), 'success')
    return redirect(url_for('surveys.index'))


@surveys_bp.route('/<int:survey_id>/duplicate', methods=['POST'])
@_require_surveys_html_access
def duplicate(survey_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    copy = Survey(
        title=f'{survey.title} (Kopie)'[:255],
        description=survey.description,
        created_by=current_user.id,
        visibility=survey.visibility,
        team_id=survey.team_id,
        layout_mode=survey.layout_mode,
        is_active=False,
        is_anonymous=bool(survey.is_anonymous),
        is_publicly_fillable=False,
    )
    copy.ensure_public_token()
    db.session.add(copy)
    db.session.flush()

    page_map: dict[int, int] = {}
    question_map: dict[int, int] = {}
    for page in survey.pages:
        new_page = SurveyPage(
            survey_id=copy.id,
            title=page.title,
            description=page.description,
            page_order=page.page_order,
        )
        db.session.add(new_page)
        db.session.flush()
        page_map[page.id] = new_page.id
        for q in page.questions:
            nq = SurveyQuestion(
                page_id=new_page.id,
                question_type=q.question_type,
                label=q.label,
                description=q.description,
                is_required=q.is_required,
                question_order=q.question_order,
            )
            nq.set_config(q.get_config())
            db.session.add(nq)
            db.session.flush()
            question_map[q.id] = nq.id

    orig_settings = survey.get_settings()
    raw_page_ui = orig_settings.get('page_ui')
    if isinstance(raw_page_ui, dict):
        remapped_page_ui = {}
        for old_pid_str, ui_val in raw_page_ui.items():
            try:
                old_pid = int(old_pid_str)
            except (TypeError, ValueError):
                continue
            if old_pid in page_map:
                remapped_page_ui[str(page_map[old_pid])] = ui_val
        orig_settings['page_ui'] = remapped_page_ui
    orig_settings['is_anonymous'] = bool(copy.is_anonymous)
    copy.set_settings(orig_settings)

    for rule in survey.logic_rules:
        new_src_q = question_map.get(rule.source_question_id)
        if not new_src_q:
            continue
        new_tgt_q = question_map.get(rule.target_question_id) if rule.target_question_id else None
        new_tgt_p = page_map.get(rule.target_page_id) if rule.target_page_id else None
        new_rule = SurveyLogicRule(
            survey_id=copy.id,
            source_question_id=new_src_q,
            operator=rule.operator,
            value_json=rule.value_json,
            action=rule.action,
            target_page_id=new_tgt_p,
            target_question_id=new_tgt_q,
            rule_order=rule.rule_order,
        )
        db.session.add(new_rule)

    db.session.commit()
    flash(translate('surveys.flash.duplicated'), 'success')
    return redirect(url_for('surveys.edit', survey_id=copy.id))


@surveys_bp.route('/<int:survey_id>/results')
@_require_surveys_html_access
def results(survey_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    responses = _load_survey_responses(survey)
    summary = build_survey_summary(survey, responses)
    results_payload = build_results_api_payload(survey, responses)
    response_meta = {r['id']: r for r in results_payload['responses']}
    return render_template(
        'surveys/results.html',
        survey=survey,
        responses=responses,
        summary=summary,
        results_payload=results_payload,
        response_meta=response_meta,
        can_edit=can_edit_item(current_user, survey, 'surveys'),
        preview_url=url_for('surveys.preview', survey_id=survey.id),
        **_sidebar_context(),
    )


@surveys_bp.route('/<int:survey_id>/results/<int:response_id>')
@_require_surveys_html_access
def result_detail(survey_id, response_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    query = SurveyResponse.query.options(selectinload(SurveyResponse.answers))
    if not survey.is_anonymous:
        query = query.options(selectinload(SurveyResponse.user))
    resp = query.filter_by(id=response_id, survey_id=survey.id, status='submitted').first_or_404()
    answer_map = {a.question_id: a for a in resp.answers}
    submitted_ids = [
        r_id
        for (r_id,) in db.session.query(SurveyResponse.id)
        .filter_by(survey_id=survey.id, status='submitted')
        .order_by(SurveyResponse.created_at.desc())
        .all()
    ]
    ordinal = (submitted_ids.index(resp.id) + 1) if resp.id in submitted_ids else resp.id
    detail_payload = build_response_detail_payload(survey, resp, ordinal=ordinal)
    formatted_answers = {
        item['question_id']: item['display_value']
        for item in detail_payload.get('answers', [])
    }
    return render_template(
        'surveys/result_detail.html',
        survey=survey,
        response=resp,
        answer_map=answer_map,
        detail_payload=detail_payload,
        formatted_answers=formatted_answers,
        can_edit=can_edit_item(current_user, survey, 'surveys'),
        **_sidebar_context(),
    )


@surveys_bp.route('/<int:survey_id>/api/results')
@_require_surveys_api_access
def api_results(survey_id):
    survey, denied = _get_survey_api(survey_id, require_edit=False)
    if denied:
        return denied
    responses = _load_survey_responses(survey)
    return jsonify(build_results_api_payload(survey, responses))


@surveys_bp.route('/<int:survey_id>/api/results/<int:response_id>')
@_require_surveys_api_access
def api_result_detail(survey_id, response_id):
    survey, denied = _get_survey_api(survey_id, require_edit=False)
    if denied:
        return denied
    query = SurveyResponse.query.options(selectinload(SurveyResponse.answers))
    if not survey.is_anonymous:
        query = query.options(selectinload(SurveyResponse.user))
    resp = query.filter_by(id=response_id, survey_id=survey.id, status='submitted').first()
    if resp is None:
        return jsonify({'ok': False, 'error': 'not_found'}), 404
    submitted_ids = [
        r_id
        for (r_id,) in db.session.query(SurveyResponse.id)
        .filter_by(survey_id=survey.id, status='submitted')
        .order_by(SurveyResponse.created_at.desc())
        .all()
    ]
    ordinal = (submitted_ids.index(resp.id) + 1) if resp.id in submitted_ids else resp.id
    return jsonify(build_response_detail_payload(survey, resp, ordinal=ordinal))


@surveys_bp.route('/<int:survey_id>/export.csv')
@_require_surveys_html_access
def export_csv(survey_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    responses = _load_survey_responses(survey)
    csv_data = export_responses_csv(survey, responses)
    disposition = _content_disposition_attachment(survey.title, survey.id, 'csv', suffix='export')
    return Response(
        csv_data,
        status=200,
        mimetype='text/csv',
        headers={
            'Content-Type': 'text/csv; charset=utf-8',
            'Content-Disposition': disposition,
            'X-Content-Type-Options': 'nosniff',
        },
    )


@surveys_bp.route('/<int:survey_id>/export.pdf')
@_require_surveys_html_access
def export_pdf(survey_id):
    survey = _get_survey_html(survey_id, require_edit=False)
    responses = _load_survey_responses(survey)
    summary = build_survey_summary(survey, responses)
    pdf_bytes = generate_survey_results_pdf(survey, summary, responses)
    disposition = _content_disposition_attachment(survey.title, survey.id, 'pdf', suffix='ergebnisse')
    return Response(
        pdf_bytes,
        status=200,
        mimetype='application/pdf',
        headers={
            'Content-Type': 'application/pdf',
            'Content-Disposition': disposition,
            'Content-Length': str(len(pdf_bytes)),
            'X-Content-Type-Options': 'nosniff',
            'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0',
            'Pragma': 'no-cache',
            'Expires': '0',
        },
    )


@surveys_bp.route('/<int:survey_id>/files/<int:response_id>/<path:filename>')
@_require_surveys_html_access
def download_file(survey_id, response_id, filename):
    survey = _get_survey_html(survey_id, require_edit=False)
    resp = SurveyResponse.query.filter_by(id=response_id, survey_id=survey.id).first_or_404()
    base_dir = os.path.realpath(
        os.path.join(current_app.config['UPLOAD_FOLDER'], 'surveys', str(survey.id), str(response_id))
    )
    for ans in resp.answers:
        if not ans.file_path:
            continue
        stored_name = os.path.basename(ans.file_path)
        if stored_name != filename:
            continue
        full_path = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], ans.file_path))
        if os.path.commonpath([base_dir, full_path]) != base_dir or not os.path.isfile(full_path):
            abort(404)
        dl_name = stored_name if survey.is_anonymous else os.path.basename(ans.value_text or stored_name)
        out = send_from_directory(
            base_dir,
            stored_name,
            as_attachment=True,
            download_name=dl_name,
        )
        out.headers['X-Content-Type-Options'] = 'nosniff'
        return out
    abort(404)


# --- Public routes ---

@surveys_bp.route('/fill/<token>')
def public_fill(token):
    survey = _survey_by_public_token(token)
    if not survey:
        flash(translate('surveys.public.not_found'), 'danger')
        return render_template('surveys/public/not_found.html'), 404

    settings = survey.get_settings()
    allow_edit = bool(settings.get('allow_edit_response'))
    verified_email = _verified_email_for_survey(token)

    if settings.get('require_email_verification') and not verified_email:
        if current_user.is_authenticated and current_user.is_email_confirmed and current_user.email:
            verified_email = _normalize_email(current_user.email)
            session[EMAIL_VERIFY_SESSION_KEY.format(token=token)] = verified_email
        else:
            return render_template(
                'surveys/public/verify_email.html',
                survey=survey,
                token=token,
                **_survey_bot_template_context('survey_verify'),
            )

    if current_user.is_authenticated and _check_user_lock(survey, current_user.id) and not allow_edit:
        return render_template('surveys/public/already_submitted.html', survey=survey)

    session_existing = _session_bound_response(survey, token, allow_submitted=allow_edit)
    if verified_email and _check_email_lock(survey, verified_email):
        if not (allow_edit and session_existing and session_existing.status == 'submitted'):
            return render_template('surveys/public/already_submitted.html', survey=survey)

    draft = session_existing or _get_or_create_draft_response(survey, token, allow_edit=allow_edit)
    if not survey.is_anonymous and verified_email and not draft.respondent_email:
        draft.respondent_email = verified_email
        db.session.commit()

    prefill = _prefill_from_response(draft) if (allow_edit and draft.status == 'submitted') else {}
    ctx = _build_fill_view_context(survey, request.args.get('page', 1), prefill_map=prefill)
    header_image_url = (
        url_for('surveys.public_header', token=token)
        if survey.header_image_path
        else None
    )

    return render_template(
        'surveys/public/fill.html',
        token=token,
        draft=draft,
        is_preview=False,
        preview_back_url=None,
        header_image_url=header_image_url,
        form_action=url_for('surveys.public_submit', token=token),
        internal_fill=False,
        **_survey_bot_template_context('survey_submit'),
        **ctx,
    )


@surveys_bp.route('/fill/<token>/verify-email', methods=['POST'])
@limiter.limit("5 per 15 minutes")
def public_verify_email(token):
    survey = _survey_by_public_token(token)
    if not survey:
        return jsonify({'ok': False, 'error': 'not_found'}), 404

    ok, err = validate_bot_protection(request, 'survey_verify')
    if not ok:
        flash(translate('surveys.public.bot_blocked'), 'danger')
        return redirect(url_for('surveys.public_fill', token=token))

    email = _normalize_email(request.form.get('email'))
    if not email or '@' not in email:
        flash(translate('surveys.public.invalid_email'), 'danger')
        return redirect(url_for('surveys.public_fill', token=token))

    if _check_email_lock(survey, email):
        flash(translate('surveys.public.already_submitted'), 'warning')
        return redirect(url_for('surveys.public_fill', token=token))

    # Cooldown: nicht öfter als alle 2 Minuten denselben Code neu senden
    existing = SurveyEmailVerification.query.filter_by(survey_id=survey.id, email=email).first()
    if existing and existing.expires_at and existing.verified_at is None:
        issued_at = existing.expires_at - timedelta(hours=24)
        if datetime.utcnow() < issued_at + timedelta(minutes=2):
            flash(translate('surveys.public.code_sent'), 'info')
            session[f'survey_pending_email_{token}'] = email
            return render_template(
                'surveys/public/confirm_code.html',
                survey=survey,
                token=token,
                email=email,
                **_survey_bot_template_context('survey_confirm'),
            )

    code = generate_confirmation_code()
    expires = datetime.utcnow() + timedelta(hours=24)
    if existing:
        existing.code = code
        existing.expires_at = expires
        existing.verified_at = None
    else:
        db.session.add(
            SurveyEmailVerification(
                survey_id=survey.id,
                email=email,
                code=code,
                expires_at=expires,
            )
        )
    db.session.commit()
    session.pop(f'survey_code_fails_{token}_{email}', None)

    subject = translate('surveys.public.verify_email_subject', title=survey.title)
    plain_text = translate('surveys.public.verify_email_body', code=code, title=survey.title)
    try:
        render_and_send_portal_email(
            subject=subject,
            recipients=[email],
            template_name='emails/confirmation_code.html',
            body_text=plain_text,
            confirmation_code=code,
            user=None,
        )
    except Exception:
        current_app.logger.exception('Survey verification email failed')

    session[f'survey_pending_email_{token}'] = email
    flash(translate('surveys.public.code_sent'), 'info')
    return render_template(
        'surveys/public/confirm_code.html',
        survey=survey,
        token=token,
        email=email,
        **_survey_bot_template_context('survey_confirm'),
    )


@surveys_bp.route('/fill/<token>/confirm-code', methods=['POST'])
@limiter.limit("10 per 15 minutes")
def public_confirm_code(token):
    survey = _survey_by_public_token(token)
    if not survey:
        return jsonify({'ok': False, 'error': 'not_found'}), 404

    ok, err = validate_bot_protection(request, 'survey_confirm')
    if not ok:
        flash(err or translate('surveys.public.bot_blocked'), 'danger')
        return redirect(url_for('surveys.public_fill', token=token))

    email = session.get(f'survey_pending_email_{token}') or _normalize_email(request.form.get('email'))
    code = (request.form.get('code') or '').strip()
    if not email or not code:
        flash(translate('surveys.public.invalid_code'), 'danger')
        return redirect(url_for('surveys.public_fill', token=token))

    fail_key = f'survey_code_fails_{token}_{email}'
    fails = int(session.get(fail_key) or 0)
    if fails >= 5:
        flash(translate('surveys.public.invalid_code'), 'danger')
        return redirect(url_for('surveys.public_fill', token=token))

    row = SurveyEmailVerification.query.filter_by(survey_id=survey.id, email=email).first()
    code_ok = (
        row
        and row.expires_at >= datetime.utcnow()
        and hmac.compare_digest(str(row.code or ''), code)
    )
    if not code_ok:
        fails += 1
        session[fail_key] = fails
        if fails >= 5 and row:
            db.session.delete(row)
            db.session.commit()
            session.pop(fail_key, None)
        flash(translate('surveys.public.invalid_code'), 'danger')
        return redirect(url_for('surveys.public_fill', token=token))

    row.verified_at = datetime.utcnow()
    session[EMAIL_VERIFY_SESSION_KEY.format(token=token)] = email
    session.pop(f'survey_pending_email_{token}', None)
    session.pop(fail_key, None)
    db.session.commit()
    flash(translate('surveys.public.email_verified'), 'success')
    return redirect(url_for('surveys.public_fill', token=token))


@surveys_bp.route('/fill/<token>/submit', methods=['POST'])
@limiter.limit('20 per 15 minutes')
def public_submit(token):
    survey = _survey_by_public_token(token)
    if not survey:
        flash(translate('surveys.public.not_found'), 'danger')
        return render_template('surveys/public/not_found.html'), 404

    ok, err = validate_bot_protection(request, 'survey_submit')
    if not ok:
        flash(translate('surveys.public.captcha_required'), 'danger')
        return redirect(url_for('surveys.public_fill', token=token))

    settings = survey.get_settings()
    allow_edit = bool(settings.get('allow_edit_response'))
    verified_email = _verified_email_for_survey(token)
    if settings.get('require_email_verification') and not verified_email:
        flash(translate('surveys.public.verify_required'), 'warning')
        return redirect(url_for('surveys.public_fill', token=token))

    if current_user.is_authenticated and _check_user_lock(survey, current_user.id) and not allow_edit:
        return render_template('surveys/public/already_submitted.html', survey=survey)

    session_existing = _session_bound_response(survey, token, allow_submitted=allow_edit)
    if verified_email and _check_email_lock(survey, verified_email):
        if not (allow_edit and session_existing and session_existing.status == 'submitted'):
            return render_template('surveys/public/already_submitted.html', survey=survey)

    header_image_url = (
        url_for('surveys.public_header', token=token)
        if survey.header_image_path
        else None
    )
    form_action = url_for('surveys.public_submit', token=token)

    all_questions = survey.all_questions()
    answers = answers_from_request(request.form, request.files, all_questions)
    is_valid, field_errors = validate_submitted_answers(survey, answers)
    if not is_valid:
        for err_msg in field_errors.values():
            flash(err_msg, 'danger')
        ctx = _build_fill_view_context(
            survey,
            request.args.get('page', 1),
            prefill_map=answers,
            field_errors=field_errors,
        )
        return (
            render_template(
                'surveys/public/fill.html',
                token=token,
                draft=None,
                is_preview=False,
                preview_back_url=None,
                header_image_url=header_image_url,
                form_action=form_action,
                internal_fill=False,
                **_survey_bot_template_context('survey_submit'),
                **ctx,
            ),
            400,
        )

    draft = _get_or_create_draft_response(survey, token, allow_edit=allow_edit)
    ok_files, file_err = _save_submission_answers(survey, draft, all_questions, answers)
    if not ok_files:
        db.session.rollback()
        flash(file_err or translate('surveys.public.required_missing', fields=''), 'danger')
        ctx = _build_fill_view_context(
            survey,
            request.args.get('page', 1),
            prefill_map=answers,
            field_errors={},
        )
        return (
            render_template(
                'surveys/public/fill.html',
                token=token,
                draft=None,
                is_preview=False,
                preview_back_url=None,
                header_image_url=header_image_url,
                form_action=form_action,
                internal_fill=False,
                **_survey_bot_template_context('survey_submit'),
                **ctx,
            ),
            400,
        )

    draft.status = 'submitted'
    draft.submitted_at = portal_now_naive()
    draft.ensure_public_token()

    if survey.is_anonymous:
        draft.user_id = None
        draft.respondent_email = None
        draft.email_verified_at = None
        draft.ip_hash = None
    else:
        draft.respondent_email = verified_email or draft.respondent_email
        draft.email_verified_at = datetime.utcnow() if verified_email else draft.email_verified_at
        if current_user.is_authenticated:
            draft.user_id = current_user.id
        client_ip = request.headers.get('X-Forwarded-For', request.remote_addr) or ''
        draft.ip_hash = hashlib.sha256(client_ip.encode()).hexdigest()[:32]

    if verified_email and settings.get('one_response_per_email'):
        normalized = _normalize_email(verified_email)
        lock = SurveyResponseLock.query.filter_by(survey_id=survey.id, email_normalized=normalized).first()
        if not lock:
            db.session.add(
                SurveyResponseLock(
                    survey_id=survey.id,
                    email_normalized=normalized,
                    response_id=None if survey.is_anonymous else draft.id,
                )
            )

    if current_user.is_authenticated and settings.get('one_response_per_user'):
        user_lock_key = f'user:{current_user.id}'
        user_lock = SurveyResponseLock.query.filter_by(survey_id=survey.id, email_normalized=user_lock_key).first()
        if not user_lock:
            db.session.add(
                SurveyResponseLock(
                    survey_id=survey.id,
                    email_normalized=user_lock_key,
                    response_id=None if survey.is_anonymous else draft.id,
                )
            )

    db.session.commit()
    try:
        from app.utils.notifications import send_survey_notification
        send_survey_notification(survey, event_kind='response')
    except Exception:
        current_app.logger.exception('Survey response notification failed')

    session_key = RESPONSE_SESSION_KEY.format(token=token)
    if allow_edit:
        session[session_key] = {'id': draft.id, 'token': draft.public_token}
    else:
        session.pop(session_key, None)

    return redirect(url_for('surveys.public_done', token=token, response_token=draft.public_token))


@surveys_bp.route('/fill/<token>/done')
def public_done(token):
    survey = Survey.query.filter_by(public_token=token, is_publicly_fillable=True).first()
    if not survey or not survey.is_active:
        return render_template('surveys/public/not_found.html'), 404
    response_token = request.args.get('response_token')
    settings = survey.get_settings()
    return render_template(
        'surveys/public/done.html',
        survey=survey,
        token=token,
        settings=settings,
        response_token=response_token,
        internal_fill=False,
    )


@surveys_bp.route('/public/header/<token>')
def public_header(token):
    survey = _survey_by_public_token(token)
    if not survey:
        abort(404)
    if not survey.header_image_path:
        return redirect(url_for('static', filename='img/placeholder.png'))
    base_dir = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], 'surveys', str(survey.id)))
    filename = os.path.basename(survey.header_image_path)
    full_path = os.path.realpath(os.path.join(base_dir, filename))
    if os.path.commonpath([base_dir, full_path]) != base_dir or not os.path.isfile(full_path):
        abort(404)
    resp = send_from_directory(base_dir, filename)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp
