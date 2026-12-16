from flask import jsonify
from flask_login import current_user

from app.models.calendar import CalendarEvent
from app.models.file import File
from app.utils.access_control import has_module_access
from app.utils.common import portal_now_naive
from app.utils.email_counts import count_unread_emails
from app.utils.chat_unread import total_unread_count_for_user


def register_dashboard_routes(api_bp, require_api_auth):
    @api_bp.route("/dashboard/stats", methods=["GET"])
    @require_api_auth
    def get_dashboard_stats():
        upcoming_events = (
            CalendarEvent.query.filter(CalendarEvent.start_time >= portal_now_naive()).count()
            if has_module_access(current_user, "module_calendar")
            else 0
        )
        unread_count = (
            total_unread_count_for_user(current_user.id)
            if has_module_access(current_user, "module_chat")
            else 0
        )
        unread_emails = (
            count_unread_emails(user=current_user)
            if has_module_access(current_user, "module_email")
            else 0
        )
        total_files = (
            File.query.filter_by(is_current=True).count()
            if has_module_access(current_user, "module_files")
            else 0
        )

        return jsonify({
            "upcoming_events": upcoming_events,
            "unread_messages": unread_count,
            "unread_emails": unread_emails,
            "total_files": total_files,
        })

    @api_bp.route("/email/unread-count", methods=["GET"])
    @require_api_auth
    def get_unread_email_count():
        if not has_module_access(current_user, "module_email"):
            return jsonify({"error": "Module disabled", "code": "module_disabled"}), 403
        try:
            from app.utils.email_counts import count_unread_emails_by_folder

            return jsonify({
                "count": count_unread_emails(user=current_user),
                "by_folder": count_unread_emails_by_folder(
                    user=current_user, all_accessible=True
                ),
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

