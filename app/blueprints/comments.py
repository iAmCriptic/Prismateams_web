from flask import Blueprint, request, jsonify, url_for
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from app import db
from app.models.comment import Comment, CommentMention
from app.models.user import User
from app.utils.notifications import send_push_notification, send_comment_notification
from app.utils.i18n import translate
from app.utils.access_control import has_module_access
from app.utils.kanban_access import can_view_board
from datetime import datetime

comments_bp = Blueprint('comments', __name__, url_prefix='/api/comments')


def _serialize_author(user):
    """Serialize author info including profile picture URL."""
    if not user:
        return {'id': None, 'name': 'Unknown', 'email': '', 'profile_picture': None, 'avatar_url': None}

    avatar_url = None
    if getattr(user, 'profile_picture', None):
        try:
            avatar_url = url_for('settings.profile_picture', filename=user.profile_picture)
        except Exception:
            avatar_url = None

    return {
        'id': user.id,
        'name': user.full_name or user.email,
        'email': user.email,
        'profile_picture': avatar_url,
        'avatar_url': avatar_url,
    }


def _check_kanban_comment_access(card_id):
    """Validate module and board permissions for kanban card comments."""
    from app.models.kanban import KanbanCard

    if not has_module_access(current_user, 'module_kanban'):
        return None, (jsonify({'error': translate('comments.errors.no_permission')}), 403)

    card = KanbanCard.query.get(card_id)
    if not card:
        return None, (jsonify({'error': translate('comments.errors.invalid_content_type')}), 404)

    board = card.list.board if card.list else None
    if not board or not can_view_board(current_user, board, allow_closed=True):
        return None, (jsonify({'error': translate('comments.errors.no_permission')}), 403)

    return card, None


def _check_comment_target_access(content_type, content_id):
    """Validate module and object permissions for comments."""
    if content_type == 'kanban_card':
        return _check_kanban_comment_access(content_id)

    if content_type == 'file':
        from app.models.file import File
        from app.utils.private_files import can_view_file

        if not has_module_access(current_user, 'module_files'):
            return None, (jsonify({'error': translate('comments.errors.no_permission')}), 403)
        file_obj = File.query.get(content_id)
        if not file_obj or file_obj.deleted_at is not None:
            return None, (jsonify({'error': translate('comments.errors.invalid_content_type')}), 404)
        if not can_view_file(file_obj, current_user):
            return None, (jsonify({'error': translate('comments.errors.no_permission')}), 403)
        return file_obj, None

    if content_type == 'wiki':
        from app.models.wiki import WikiPage
        from app.utils.module_visibility import can_view_item

        if not has_module_access(current_user, 'module_wiki'):
            return None, (jsonify({'error': translate('comments.errors.no_permission')}), 403)
        page = WikiPage.query.get(content_id)
        if not page:
            return None, (jsonify({'error': translate('comments.errors.invalid_content_type')}), 404)
        if not can_view_item(current_user, page, 'wiki'):
            return None, (jsonify({'error': translate('comments.errors.no_permission')}), 403)
        return page, None

    return None, (jsonify({'error': translate('comments.errors.invalid_content_type')}), 400)


def process_mentions(comment_text, comment_id):
    """Verarbeitet @-Mentions im Kommentar-Text und erstellt CommentMention-Einträge."""
    # Extrahiere Mentions aus dem Text
    mentions = Comment.extract_mentions(comment_text)
    
    if not mentions:
        return []
    
    existing_mention_user_ids = {
        row[0]
        for row in db.session.query(CommentMention.user_id)
        .filter(CommentMention.comment_id == comment_id)
        .all()
    }
    created_mentions = []
    
    for mention_text in mentions:
        # Versuche Benutzer zu finden
        # Zuerst nach vollem Namen suchen (z.B. "Max Mustermann")
        if ' ' in mention_text:
            parts = mention_text.split(' ', 1)
            user = User.query.filter(
                db.and_(
                    User.is_active == True,
                    User.first_name.ilike(f"%{parts[0]}%"),
                    User.last_name.ilike(f"%{parts[1]}%")
                )
            ).first()
        else:
            # Suche nach E-Mail oder Vor-/Nachname
            user = User.query.filter(
                db.and_(
                    User.is_active == True,
                    db.or_(
                        User.email.ilike(f"%{mention_text}%"),
                        User.first_name.ilike(f"%{mention_text}%"),
                        User.last_name.ilike(f"%{mention_text}%")
                    )
                )
            ).first()
        
        if user and user.id != current_user.id:
            # Prüfe ob Mention bereits existiert
            if user.id not in existing_mention_user_ids:
                mention = CommentMention(
                    comment_id=comment_id,
                    user_id=user.id
                )
                db.session.add(mention)
                existing_mention_user_ids.add(user.id)
                created_mentions.append((user, mention))
    
    db.session.commit()
    return created_mentions


def send_mention_notifications(comment, mentions):
    """Sendet Benachrichtigungen für @-Mentions."""
    for user, mention in mentions:
        if send_comment_notification(
            comment,
            event_kind='mention',
            target_user_id=user.id,
            actor=current_user,
        ):
            mention.notification_sent = True
            mention.notification_sent_at = datetime.utcnow()
            db.session.commit()


@comments_bp.route('/<content_type>/<int:content_id>', methods=['GET'])
@login_required
def get_comments(content_type, content_id):
    """Holt alle Kommentare für ein Objekt."""
    if content_type not in ['file', 'wiki', 'kanban_card']:
        return jsonify({'error': translate('comments.errors.invalid_content_type')}), 400

    _target, error = _check_comment_target_access(content_type, content_id)
    if error:
        return error
    
    # Lade alle nicht-gelöschten Kommentare des Objekts in einer einzigen Query
    all_comments = (
        Comment.query.options(joinedload(Comment.author))
        .filter_by(
            content_type=content_type,
            content_id=content_id,
            is_deleted=False,
        )
        .order_by(Comment.created_at.asc())
        .all()
    )
    children_by_parent = {}
    for c in all_comments:
        children_by_parent.setdefault(c.parent_id, []).append(c)

    def _build_tree(parent_id):
        return [
            {
                'id': c.id,
                'content': c.content,
                'author': _serialize_author(c.author),
                'created_at': c.created_at.isoformat(),
                'updated_at': c.updated_at.isoformat(),
                'replies': _build_tree(c.id),
            }
            for c in children_by_parent.get(parent_id, ())
        ]

    return jsonify({'comments': _build_tree(None)})


def get_replies(parent_id):
    """Hilfsfunktion zum Laden von Antworten."""
    replies = Comment.query.filter_by(
        parent_id=parent_id,
        is_deleted=False
    ).order_by(Comment.created_at.asc()).all()
    
    result = []
    for reply in replies:
        result.append({
            'id': reply.id,
            'content': reply.content,
            'author': _serialize_author(reply.author),
            'created_at': reply.created_at.isoformat(),
            'updated_at': reply.updated_at.isoformat(),
            'replies': get_replies(reply.id)  # Rekursiv für verschachtelte Threads
        })
    
    return result


@comments_bp.route('/<content_type>/<int:content_id>', methods=['POST'])
@login_required
def create_comment(content_type, content_id):
    """Erstellt einen neuen Kommentar."""
    if content_type not in ['file', 'wiki', 'kanban_card']:
        return jsonify({'error': translate('comments.errors.invalid_content_type')}), 400

    target_obj, error = _check_comment_target_access(content_type, content_id)
    if error:
        return error
    
    # Prüfe ob Kommentare für .md Dateien deaktiviert sind
    if content_type == 'file':
        if target_obj and target_obj.name.endswith('.md'):
            return jsonify({'error': translate('comments.errors.comments_disabled_markdown')}), 403
    
    data = request.get_json()
    content = data.get('content', '').strip()
    parent_id = data.get('parent_id', None)
    
    if not content:
        return jsonify({'error': translate('comments.errors.comment_content_empty')}), 400
    
    # Prüfe ob parent_id gültig ist (falls vorhanden)
    if parent_id:
        parent_comment = Comment.query.get(parent_id)
        if not parent_comment or parent_comment.is_deleted:
            return jsonify({'error': translate('comments.errors.invalid_parent_comment')}), 400
        if parent_comment.content_type != content_type or parent_comment.content_id != content_id:
            return jsonify({'error': translate('comments.errors.parent_comment_mismatch')}), 400
    
    # Erstelle Kommentar
    comment = Comment(
        content_type=content_type,
        content_id=content_id,
        content=content,
        author_id=current_user.id,
        parent_id=parent_id
    )
    
    db.session.add(comment)
    db.session.commit()

    if content_type == 'kanban_card':
        try:
            from app.models.kanban import KanbanCard
            card = KanbanCard.query.get(content_id)
            if card and card.list:
                from app.blueprints.kanban.helpers import _log_activity
                snippet = (content[:80] + '…') if len(content) > 80 else content
                _log_activity(card.list.board_id, 'comment_added', detail=snippet, card_id=card.id)
                db.session.commit()
        except Exception:
            pass

    # Verarbeite Mentions
    mentions = process_mentions(content, comment.id)
    
    # Sende Benachrichtigungen für Mentions
    if mentions:
        send_mention_notifications(comment, mentions)

    # Benachrichtige bei Antworten den Autor des Elternkommentars
    if parent_id and parent_comment and parent_comment.author_id != current_user.id:
        mentioned_uids = {u.id for u, _ in mentions} if mentions else set()
        if parent_comment.author_id not in mentioned_uids:
            send_comment_notification(
                comment,
                event_kind='reply',
                target_user_id=parent_comment.author_id,
                actor=current_user,
            )
    
    return jsonify({
        'success': True,
        'comment': {
            'id': comment.id,
            'content': comment.content,
            'author': _serialize_author(comment.author),
            'created_at': comment.created_at.isoformat(),
            'updated_at': comment.updated_at.isoformat(),
            'replies': []
        }
    }), 201


@comments_bp.route('/<int:comment_id>', methods=['PUT'])
@login_required
def update_comment(comment_id):
    """Aktualisiert einen Kommentar."""
    comment = Comment.query.get_or_404(comment_id)
    _target, error = _check_comment_target_access(comment.content_type, comment.content_id)
    if error:
        return error
    
    # Prüfe Berechtigung
    if comment.author_id != current_user.id:
        return jsonify({'error': translate('comments.errors.no_permission')}), 403
    
    if comment.is_deleted:
        return jsonify({'error': translate('comments.errors.comment_deleted')}), 400
    
    data = request.get_json()
    content = data.get('content', '').strip()
    
    if not content:
        return jsonify({'error': translate('comments.errors.comment_content_empty')}), 400
    
    comment.content = content
    comment.updated_at = datetime.utcnow()
    
    db.session.commit()
    
    return jsonify({
        'success': True,
        'comment': {
            'id': comment.id,
            'content': comment.content,
            'updated_at': comment.updated_at.isoformat()
        }
    })


@comments_bp.route('/<int:comment_id>', methods=['DELETE'])
@login_required
def delete_comment(comment_id):
    """Löscht einen Kommentar (Soft Delete)."""
    comment = Comment.query.get_or_404(comment_id)
    _target, error = _check_comment_target_access(comment.content_type, comment.content_id)
    if error:
        return error
    
    # Prüfe Berechtigung
    if comment.author_id != current_user.id:
        return jsonify({'error': translate('comments.errors.no_permission')}), 403
    
    comment.soft_delete()
    
    return jsonify({'success': True})


@comments_bp.route('/users/search', methods=['GET'])
@login_required
def search_users():
    """Sucht Benutzer für @-Mention-Autovervollständigung."""
    query = request.args.get('q', '').strip()
    limit = request.args.get('limit', type=int) or 3
    limit = max(1, min(limit, 10))

    filters = [User.is_active == True]
    if query:
        filters.append(db.or_(
            User.first_name.ilike(f"%{query}%"),
            User.last_name.ilike(f"%{query}%"),
            User.email.ilike(f"%{query}%"),
            db.func.concat(User.first_name, ' ', User.last_name).ilike(f"%{query}%")
        ))

    users = User.query.filter(db.and_(*filters)).order_by(
        User.first_name.asc(), User.last_name.asc()
    ).limit(limit).all()
    
    result = []
    for user in users:
        result.append({
            'id': user.id,
            'name': user.full_name,
            'email': user.email,
            'mention': f"@{user.first_name} {user.last_name}"
        })
    
    return jsonify({'users': result})

