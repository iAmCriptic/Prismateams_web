from __future__ import annotations

from datetime import datetime
from flask import abort, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload
from app import db
from app.models.kanban import (
    KanbanActivity,
    KanbanActivityRead,
    KanbanBoard,
    KanbanBoardTemplate,
    KanbanBoardView,
)
from app.models.team import Team
from app.utils.access_control import check_module_access
from app.utils.list_pagination import paginate_list
from app.utils.kanban_access import (
    VISIBILITY_PRIVATE,
    VISIBILITY_PUBLIC,
    VISIBILITY_TEAM,
    accessible_boards_query,
    can_edit_board,
    can_manage_board,
    can_view_board,
    get_allowed_visibilities,
)
from app.utils.onlyoffice import is_onlyoffice_enabled
from app.blueprints.kanban._bp import BOARD_BACKGROUNDS, kanban_bp
from app.blueprints.kanban.helpers import (
    _board_background_css,
    _board_cover_url,
    _kanban_sse_url,
    _serialize_board,
    _track_view,
    _user_kanban_teams,
    find_board,
)

@kanban_bp.route('/')
@login_required
@check_module_access('module_kanban')
def index():
    section = (request.args.get('section') or 'all').strip().lower()
    if section not in ('all', 'recent', 'private', 'team', 'public'):
        section = 'all'
    filter_team_id = None
    if section == 'team':
        try:
            filter_team_id = int(request.args.get('team_id') or 0) or None
        except (TypeError, ValueError):
            filter_team_id = None

    teams = _user_kanban_teams(current_user)
    allowed = set(get_allowed_visibilities(current_user))
    search_query = (request.args.get('q') or '').strip()

    board_filter = (request.args.get('board_filter') or '').strip().lower()
    if board_filter not in ('mine', 'unread'):
        board_filter = ''

    sort_by = (request.args.get('sort') or 'updated_desc').strip().lower()
    if sort_by not in ('updated_desc', 'updated_asc', 'title_asc', 'title_desc', 'newest', 'oldest'):
        sort_by = 'updated_desc'

    sort_orders = {
        'updated_desc': KanbanBoard.updated_at.desc(),
        'updated_asc': KanbanBoard.updated_at.asc(),
        'title_asc': func.lower(KanbanBoard.title).asc(),
        'title_desc': func.lower(KanbanBoard.title).desc(),
        'newest': KanbanBoard.created_at.desc(),
        'oldest': KanbanBoard.created_at.asc(),
    }

    has_active_filter = bool(board_filter or sort_by != 'updated_desc')

    base = (
        accessible_boards_query(current_user, include_closed=False)
        .options(joinedload(KanbanBoard.team), selectinload(KanbanBoard.members))
        .order_by(sort_orders[sort_by])
    )
    if search_query:
        base = base.filter(KanbanBoard.title.ilike(f"%{search_query}%"))
    if board_filter == 'mine':
        base = base.filter(KanbanBoard.created_by == current_user.id)
    elif board_filter == 'unread':
        read_subq_filter = select(KanbanActivityRead.activity_id).filter_by(user_id=current_user.id)
        unread_board_subq = (
            select(KanbanActivity.board_id)
            .filter(KanbanActivity.user_id != current_user.id)
            .filter(KanbanActivity.id.not_in(read_subq_filter))
            .distinct()
        )
        base = base.filter(KanbanBoard.id.in_(unread_board_subq))

    def vis_query(vis):
        return base.filter(KanbanBoard.visibility == vis)

    if filter_team_id and not any(t.id == filter_team_id for t in teams):
        has_shared_team_board = vis_query(VISIBILITY_TEAM).filter(KanbanBoard.team_id == filter_team_id).first() is not None
        if not has_shared_team_board:
            filter_team_id = None
            section = 'all'

    recent_views = (
        KanbanBoardView.query.filter_by(user_id=current_user.id)
        .options(
            joinedload(KanbanBoardView.board).joinedload(KanbanBoard.team),
            joinedload(KanbanBoardView.board).selectinload(KanbanBoard.members),
        )
        .order_by(KanbanBoardView.viewed_at.desc())
        .limit(8)
        .all()
    )
    recent_unread_ids = None
    if board_filter == 'unread' and section in ('all', 'recent'):
        recent_candidate_ids = [
            v.board.id for v in recent_views
            if v.board and not v.board.closed_at
        ]
        if recent_candidate_ids:
            read_subq_recent = select(KanbanActivityRead.activity_id).filter_by(user_id=current_user.id)
            recent_unread_ids = {
                row[0] for row in db.session.query(KanbanActivity.board_id)
                .filter(KanbanActivity.board_id.in_(recent_candidate_ids))
                .filter(KanbanActivity.user_id != current_user.id)
                .filter(KanbanActivity.id.not_in(read_subq_recent))
                .distinct()
                .all()
            }
        else:
            recent_unread_ids = set()

    recent_boards = []
    if section in ('all', 'recent'):
        for v in recent_views:
            b = v.board
            if not b or b.closed_at or not can_view_board(current_user, b):
                continue
            if search_query and search_query.lower() not in (b.title or '').lower():
                continue
            if board_filter == 'mine' and b.created_by != current_user.id:
                continue
            if board_filter == 'unread' and recent_unread_ids is not None and b.id not in recent_unread_ids:
                continue
            recent_boards.append(b)
        if sort_by == 'updated_asc':
            recent_boards.sort(key=lambda b: b.updated_at or datetime.min)
        elif sort_by == 'title_asc':
            recent_boards.sort(key=lambda b: (b.title or '').lower())
        elif sort_by == 'title_desc':
            recent_boards.sort(key=lambda b: (b.title or '').lower(), reverse=True)
        elif sort_by == 'newest':
            recent_boards.sort(key=lambda b: b.created_at or datetime.min, reverse=True)
        elif sort_by == 'oldest':
            recent_boards.sort(key=lambda b: b.created_at or datetime.min)

    private_boards = []
    public_boards = []
    selected_team_boards = []
    team_board_groups = []
    list_has_more = False
    list_page = 1
    private_has_more = False
    public_has_more = False

    all_first_page = section == 'all'

    if section in ('all', 'private') and VISIBILITY_PRIVATE in allowed:
        items, pag = paginate_list(vis_query(VISIBILITY_PRIVATE), page=1 if all_first_page else None)
        private_boards = items
        private_has_more = pag.has_next
        if section == 'private':
            list_has_more = pag.has_next
            list_page = pag.page

    if section in ('all', 'public') and VISIBILITY_PUBLIC in allowed:
        items, pag = paginate_list(vis_query(VISIBILITY_PUBLIC), page=1 if all_first_page else None)
        public_boards = items
        public_has_more = pag.has_next
        if section == 'public':
            list_has_more = pag.has_next
            list_page = pag.page

    if VISIBILITY_TEAM in allowed and section in ('all', 'team'):
        if section == 'team':
            team_query = vis_query(VISIBILITY_TEAM)
            if filter_team_id:
                team_query = team_query.filter(KanbanBoard.team_id == filter_team_id)
            items, pag = paginate_list(team_query)
            selected_team_boards = items
            list_has_more = pag.has_next
            list_page = pag.page
        else:
            team_ids_with_boards = [
                row[0] for row in vis_query(VISIBILITY_TEAM)
                .filter(KanbanBoard.team_id.isnot(None))
                .order_by(None)
                .with_entities(KanbanBoard.team_id)
                .distinct()
                .all()
            ]
            all_teams_map = {t.id: t for t in teams}
            missing_team_ids = [tid for tid in team_ids_with_boards if tid not in all_teams_map]
            if missing_team_ids:
                for t in Team.query.filter(Team.id.in_(missing_team_ids)).order_by(Team.name).all():
                    all_teams_map[t.id] = t
            display_teams = sorted(all_teams_map.values(), key=lambda t: t.name.lower())

            for team in display_teams:
                team_query = vis_query(VISIBILITY_TEAM).filter(KanbanBoard.team_id == team.id)
                items, pag = paginate_list(team_query, page=1)
                if items:
                    team_board_groups.append({
                        'team': team,
                        'boards': items,
                        'has_more': pag.has_next,
                        'page': pag.page,
                        'lazy_url': url_for(
                            'kanban.index',
                            section='team',
                            team_id=team.id,
                            board_filter=board_filter or None,
                            sort=sort_by if sort_by != 'updated_desc' else None,
                            q=search_query or None,
                        ),
                    })
            items, pag = paginate_list(
                vis_query(VISIBILITY_TEAM).filter(KanbanBoard.team_id.is_(None)),
                page=1,
            )
            if items:
                team_board_groups.append({
                    'team': None,
                    'boards': items,
                    'has_more': False,
                    'page': pag.page,
                    'lazy_url': None,
                })

    templates = KanbanBoardTemplate.query.filter(
        db.or_(
            KanbanBoardTemplate.is_global.is_(True),
            KanbanBoardTemplate.created_by == current_user.id,
        )
    ).order_by(KanbanBoardTemplate.name).all()

    displayed = list(recent_boards) + list(private_boards) + list(public_boards) + list(selected_team_boards)
    for group in team_board_groups:
        displayed.extend(group.get('boards') or [])
    manageable_ids = {b.id for b in displayed if can_manage_board(current_user, b)}

    all_board_ids = {b.id for b in displayed if b}
    unread_counts_by_board = {}
    if all_board_ids and getattr(current_user, 'is_authenticated', False):
        try:
            read_subq = select(KanbanActivityRead.activity_id).filter_by(user_id=current_user.id)
            counts = (
                db.session.query(KanbanActivity.board_id, func.count(KanbanActivity.id))
                .filter(KanbanActivity.board_id.in_(all_board_ids))
                .filter(KanbanActivity.user_id != current_user.id)
                .filter(KanbanActivity.id.not_in(read_subq))
                .group_by(KanbanActivity.board_id)
                .all()
            )
            unread_counts_by_board = {board_id: cnt for board_id, cnt in counts if cnt > 0}
        except Exception:
            unread_counts_by_board = {}

    active_nav = f'team-{filter_team_id}' if section == 'team' and filter_team_id else section

    return render_template(
        'kanban/index.html',
        recent_boards=recent_boards,
        private_boards=private_boards,
        team_boards=selected_team_boards,
        team_board_groups=team_board_groups,
        public_boards=public_boards,
        allowed_visibilities=get_allowed_visibilities(current_user),
        teams=teams,
        templates=templates,
        backgrounds=BOARD_BACKGROUNDS,
        show_closed_link=True,
        manageable_ids=manageable_ids,
        unread_counts_by_board=unread_counts_by_board,
        section_filter=section,
        filter_team_id=filter_team_id,
        search_query=search_query,
        board_filter=board_filter,
        sort_by=sort_by,
        has_active_filter=has_active_filter,
        active_nav=active_nav,
        list_has_more=list_has_more,
        list_page=list_page,
        private_has_more=private_has_more,
        public_has_more=public_has_more,
    )


@kanban_bp.route('/closed')
@login_required
@check_module_access('module_kanban')
def closed_boards():
    boards = (
        accessible_boards_query(current_user, include_closed=True)
        .options(joinedload(KanbanBoard.team), selectinload(KanbanBoard.members))
        .filter(KanbanBoard.closed_at.isnot(None))
        .order_by(KanbanBoard.closed_at.desc())
        .all()
    )
    boards = [b for b in boards if can_manage_board(current_user, b) or can_view_board(current_user, b)]
    return render_template(
        'kanban/closed.html',
        boards=boards,
        allowed_visibilities=get_allowed_visibilities(current_user),
        teams=_user_kanban_teams(current_user),
        active_nav='closed',
        create_modal=False,
    )


@kanban_bp.route('/board/<board_id>')
@login_required
@check_module_access('module_kanban')
def board(board_id):
    board_obj = find_board(board_id)
    if not board_obj:
        abort(404)
    if board_obj.closed_at:
        if not can_manage_board(current_user, board_obj):
            abort(404)
    elif not can_view_board(current_user, board_obj):
        abort(404)

    _track_view(board_obj)
    db.session.commit()

    cover_url = _board_cover_url(board_obj)
    return render_template(
        'kanban/board.html',
        board=board_obj,
        board_json=_serialize_board(board_obj, full=True),
        background_css=_board_background_css(board_obj),
        background_image_url=cover_url,
        backgrounds=BOARD_BACKGROUNDS,
        can_edit=can_edit_board(current_user, board_obj),
        can_manage=can_manage_board(current_user, board_obj),
        onlyoffice_enabled=is_onlyoffice_enabled(),
        share_token='',
        is_share=False,
        share_scope='board',
        shared_list_id=None,
        shared_card_id=None,
        share_title=None,
        kanban_sse_url=_kanban_sse_url(board_obj.id, is_share=False),
    )
