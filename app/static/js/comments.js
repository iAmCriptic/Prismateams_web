/**
 * Kommentar-System JavaScript
 * Verwaltet Kommentare für Dateien, Wiki-Seiten und Canvas
 */

const COMMENTS_I18N = window.COMMENTS_I18N || {};
const COMMENTS_LOCALE = COMMENTS_I18N.locale || navigator.language || 'en-US';
const COMMENTS_RTF = typeof Intl !== 'undefined' && Intl.RelativeTimeFormat
    ? new Intl.RelativeTimeFormat(COMMENTS_LOCALE, { numeric: 'auto' })
    : null;
const COMMENTS_DATE_FORMAT = typeof Intl !== 'undefined' && Intl.DateTimeFormat
    ? new Intl.DateTimeFormat(COMMENTS_LOCALE, { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' })
    : null;

function commentsGet(path, fallback = '') {
    return path.split('.').reduce((obj, key) => (obj && obj[key] !== undefined ? obj[key] : undefined), COMMENTS_I18N) ?? fallback;
}

function commentsString(path, fallback, replacements = {}) {
    const template = commentsGet(path, fallback);
    return template.replace(/\{(\w+)\}/g, (_, key) => (replacements[key] !== undefined ? replacements[key] : `{${key}}`));
}

class CommentSystem {
    constructor(contentType, contentId, containerId) {
        this.contentType = contentType;
        this.contentId = contentId;
        this.containerId = containerId;
        this.currentUserId = null;
        this.mentionCache = {};
        this.translate = (path, fallback, vars = {}) => commentsString(path, fallback, vars);
        this.init();
    }
    
    init() {
        // Hole aktuelle Benutzer-ID (wird vom Template gesetzt)
        const userElement = document.getElementById('current-user-id');
        if (userElement && userElement.dataset.userId) {
            this.currentUserId = parseInt(userElement.dataset.userId);
        }
        
        this.loadComments();
        this.setupEventListeners();
    }
    
    setupEventListeners() {
        const container = document.getElementById(this.containerId);
        if (!container) return;
        
        // Submit-Button für neuen Kommentar
        const submitBtn = container.querySelector('.comment-submit-btn');
        if (submitBtn) {
            submitBtn.addEventListener('click', () => this.createComment());
        }
        
        // Enter-Taste für Kommentar-Erstellung (Ctrl+Enter)
        const textarea = container.querySelector('.comment-textarea');
        if (textarea) {
            textarea.addEventListener('keydown', (e) => {
                if (e.ctrlKey && e.key === 'Enter') {
                    this.createComment();
                }
            });
            
            // @-Mention Autovervollständigung
            textarea.addEventListener('input', (e) => this.handleMentionInput(e));
            textarea.addEventListener('keydown', (e) => this.handleMentionKeydown(e));
        }
    }
    
    async loadComments() {
        const container = document.getElementById(this.containerId);
        if (!container) return;
        
        const commentsList = container.querySelector('.comments-list');
        if (!commentsList) return;
        
        commentsList.classList.add('is-empty');
        commentsList.innerHTML = `<div class="comment-loading">${this.translate('list.loading', 'Loading comments...')}</div>`;
        
        try {
            const response = await fetch(`/api/comments/${this.contentType}/${this.contentId}`);
            const data = await response.json();
            
            if (data.comments && data.comments.length > 0) {
                commentsList.classList.remove('is-empty');
                this.renderComments(data.comments, commentsList);
                this.updateCommentCount(data.comments.length);
            } else {
                commentsList.classList.add('is-empty');
                commentsList.innerHTML = this.statusMessageHtml(
                    this.translate('list.empty', 'No comments yet'),
                    'info',
                    'bi-chat-dots'
                );
            }
        } catch (error) {
            console.error('Error loading comments:', error);
            commentsList.classList.add('is-empty');
            commentsList.innerHTML = this.statusMessageHtml(
                this.translate('list.error', 'Failed to load comments'),
                'danger',
                'bi-exclamation-circle'
            );
        }
    }

    statusMessageHtml(message, variant = 'info', icon = 'bi-info-circle') {
        const safeVariant = ['info', 'success', 'warning', 'danger'].includes(variant) ? variant : 'info';
        return `
            <div class="comment-empty alert portal-msg portal-msg--${safeVariant}" role="status">
                <div class="portal-msg__body">
                    <div class="portal-msg__icon" aria-hidden="true"><i class="bi ${icon}"></i></div>
                    <div class="portal-msg__content">
                        <p class="portal-msg__text">${this.escapeHtml(message)}</p>
                    </div>
                </div>
            </div>
        `;
    }

    notify(message, category = 'info') {
        if (typeof window.showAppBanner === 'function') {
            window.showAppBanner(message, category);
            return;
        }
        window.alert(message);
    }
    
    renderComments(comments, container) {
        if (!comments || comments.length === 0) {
            container.classList.add('is-empty');
            container.innerHTML = this.statusMessageHtml(
                this.translate('list.empty', 'No comments yet'),
                'info',
                'bi-chat-dots'
            );
            return;
        }
        
        container.classList.remove('is-empty');
        container.innerHTML = '';
        comments.forEach(comment => {
            const commentElement = this.createCommentElement(comment);
            container.appendChild(commentElement);
        });
    }
    
    createCommentElement(comment) {
        const li = document.createElement('li');
        li.className = 'comment-item';
        li.dataset.commentId = comment.id;
        
        const author = comment.author || { name: '?', profile_picture: null, avatar_url: null };
        const avatar = this.getAvatar(author);
        const formattedDate = this.formatDate(comment.created_at);
        const formattedContent = this.formatContent(comment.content);
        
        li.innerHTML = `
            <div class="comment-header">
                <div class="comment-avatar">${avatar}</div>
                <div>
                    <span class="comment-author">${this.escapeHtml(author.name || '')}</span>
                    <span class="comment-date">${formattedDate}</span>
                </div>
            </div>
            <div class="comment-content">${formattedContent}</div>
            <div class="comment-actions">
                <button class="comment-action-btn reply-btn" data-comment-id="${comment.id}">
                    <i class="bi bi-reply"></i> ${this.translate('actions.reply', 'Reply')}
                </button>
                ${author.id && author.id === this.currentUserId ? `
                    <button class="comment-action-btn edit-btn" data-comment-id="${comment.id}">
                        <i class="bi bi-pencil"></i> ${this.translate('actions.edit', 'Edit')}
                    </button>
                    <button class="comment-action-btn danger delete-btn" data-comment-id="${comment.id}">
                        <i class="bi bi-trash"></i> ${this.translate('actions.delete', 'Delete')}
                    </button>
                ` : ''}
            </div>
            ${comment.replies && comment.replies.length > 0 ? `
                <div class="comment-replies">
                    ${comment.replies.map(reply => this.createCommentElement(reply).outerHTML).join('')}
                </div>
            ` : ''}
        `;
        
        // Event Listener für Buttons
        const replyBtn = li.querySelector('.reply-btn');
        if (replyBtn) {
            replyBtn.addEventListener('click', () => this.showReplyForm(comment.id));
        }
        
        const editBtn = li.querySelector('.edit-btn');
        if (editBtn) {
            editBtn.addEventListener('click', () => this.showEditForm(comment.id));
        }
        
        const deleteBtn = li.querySelector('.delete-btn');
        if (deleteBtn) {
            deleteBtn.addEventListener('click', () => this.deleteComment(comment.id));
        }
        
        return li;
    }
    
    getAvatar(author) {
        if (!author) return '?';
        const name = (author.name || '').trim();
        const parts = name.split(/\s+/).filter(Boolean);
        let initials = '?';
        if (parts.length === 1) {
            initials = parts[0].substring(0, 2).toUpperCase();
        } else if (parts.length > 1) {
            initials = (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
        }

        let picUrl = (author.avatar_url || author.profile_picture || '').trim();
        if (picUrl && !picUrl.startsWith('/') && !picUrl.startsWith('http://') && !picUrl.startsWith('https://') && !picUrl.startsWith('data:')) {
            picUrl = `/settings/profile-picture/${encodeURIComponent(picUrl)}`;
        }
        if (window.PrismateamsAvatar) {
            return window.PrismateamsAvatar.renderHtml({
                name,
                imageUrl: picUrl,
                size: 32,
                alt: ''
            });
        }
        if (picUrl) {
            return `<img src="${this.escapeHtml(picUrl)}" alt="" onerror="this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='inline';"><span class="avatar-initials" style="display:none;">${this.escapeHtml(initials)}</span>`;
        }
        return `<span class="avatar-initials">${this.escapeHtml(initials)}</span>`;
    }
    
    formatDate(dateString) {
        const date = new Date(dateString);
        const now = new Date();
        const diffMs = now - date;
        const diffMins = Math.floor(diffMs / 60000);
        const diffHours = Math.floor(diffMs / 3600000);
        const diffDays = Math.floor(diffMs / 86400000);
        
        if (diffMins < 1) {
            return this.translate('time.just_now', 'just now');
        }
        if (diffMins < 60) {
            if (COMMENTS_RTF) {
                return COMMENTS_RTF.format(-diffMins, 'minute');
            }
            const key = diffMins === 1 ? 'time.minutes_one' : 'time.minutes_other';
            return this.translate(key, '{count} minutes ago', { count: diffMins });
        }
        if (diffHours < 24) {
            if (COMMENTS_RTF) {
                return COMMENTS_RTF.format(-diffHours, 'hour');
            }
            const key = diffHours === 1 ? 'time.hours_one' : 'time.hours_other';
            return this.translate(key, '{count} hours ago', { count: diffHours });
        }
        if (diffDays < 7) {
            if (COMMENTS_RTF) {
                return COMMENTS_RTF.format(-diffDays, 'day');
            }
            const key = diffDays === 1 ? 'time.days_one' : 'time.days_other';
            return this.translate(key, '{count} days ago', { count: diffDays });
        }
        
        if (COMMENTS_DATE_FORMAT) {
            return COMMENTS_DATE_FORMAT.format(date);
        }
        return date.toLocaleString(COMMENTS_LOCALE);
    }
    
    formatContent(content) {
        // Ersetze @-Mentions mit Links
        const mentionRegex = /@(\w+(?:\s+\w+)?)/g;
        return this.escapeHtml(content).replace(mentionRegex, '<span class="mention">@$1</span>');
    }
    
    async createComment(parentId = null) {
        const container = document.getElementById(this.containerId);
        const textarea = parentId 
            ? container.querySelector(`.comment-reply-form[data-parent-id="${parentId}"] .comment-textarea`)
            : container.querySelector('.comment-textarea');
        
        if (!textarea) return;
        
        const content = textarea.value.trim();
        if (!content) {
            this.notify(this.translate('alerts.content_required', 'Please enter a comment.'), 'warning');
            return;
        }
        
        const submitBtn = parentId
            ? container.querySelector(`.comment-reply-form[data-parent-id="${parentId}"] .comment-submit-btn`)
            : container.querySelector('.comment-submit-btn');
        const submitDefaultHtml = submitBtn ? submitBtn.innerHTML : '';
        
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerHTML = `<i class="bi bi-hourglass-split" aria-hidden="true"></i><span>${this.translate('form.sending', 'Sending...')}</span>`;
        }
        
        try {
            const response = await fetch(`/api/comments/${this.contentType}/${this.contentId}`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({
                    content: content,
                    parent_id: parentId
                })
            });
            
            const data = await response.json();
            
            if (data.success) {
                textarea.value = '';
                this.hideMentionSuggestions();
                this.loadComments();
                
                // Verstecke Reply-Form falls vorhanden
                if (parentId) {
                    const replyForm = container.querySelector(`.comment-reply-form[data-parent-id="${parentId}"]`);
                    if (replyForm) {
                        replyForm.remove();
                    }
                }
            } else {
                const errorDetail = data.error || this.translate('alerts.unknown_error', 'Unknown error');
                this.notify(`${this.translate('alerts.create_error', 'Failed to create comment.')} ${errorDetail}`, 'danger');
            }
        } catch (error) {
            console.error('Error creating comment:', error);
            this.notify(this.translate('alerts.create_error', 'Failed to create comment.'), 'danger');
        } finally {
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.innerHTML = submitDefaultHtml || `<i class="bi bi-send" aria-hidden="true"></i><span>${this.translate('form.submit', 'Send comment')}</span>`;
            }
        }
    }
    
    showReplyForm(parentId) {
        const container = document.getElementById(this.containerId);
        
        // Entferne vorhandene Reply-Forms
        container.querySelectorAll('.comment-reply-form').forEach(form => form.remove());
        
        const parentComment = container.querySelector(`.comment-item[data-comment-id="${parentId}"]`);
        if (!parentComment) return;
        
        const replyPlaceholder = this.translate('reply.placeholder', 'Write a reply...');
        const replyCancel = this.translate('reply.cancel', 'Cancel');
        const replySubmit = this.translate('reply.submit', 'Reply');
        
        const replyForm = document.createElement('div');
        replyForm.className = 'comment-reply-form';
        replyForm.dataset.parentId = parentId;
        replyForm.innerHTML = `
            <div class="comment-input-wrapper">
                <textarea class="comment-textarea" placeholder="${replyPlaceholder}"></textarea>
                <div class="comment-mention-suggestions"></div>
            </div>
            <div class="comment-form-actions">
                <button type="button" class="btn btn-outline-secondary btn-sm" onclick="this.closest('.comment-reply-form').remove()">
                    ${replyCancel}
                </button>
                <button type="button" class="btn btn-accent btn-sm comment-submit-btn" onclick="window.commentSystem.createComment(${parentId})">
                    <i class="bi bi-reply" aria-hidden="true"></i><span>${replySubmit}</span>
                </button>
            </div>
        `;
        
        parentComment.appendChild(replyForm);
        
        // Event Listener für Textarea
        const textarea = replyForm.querySelector('.comment-textarea');
        if (textarea) {
            textarea.focus();
            textarea.addEventListener('input', (e) => this.handleMentionInput(e));
            textarea.addEventListener('keydown', (e) => {
                if (e.ctrlKey && e.key === 'Enter') {
                    this.createComment(parentId);
                } else {
                    this.handleMentionKeydown(e);
                }
            });
        }
    }
    
    async showEditForm(commentId) {
        const container = document.getElementById(this.containerId);
        const commentItem = container.querySelector(`.comment-item[data-comment-id="${commentId}"]`);
        if (!commentItem) return;
        
        const contentDiv = commentItem.querySelector('.comment-content');
        const currentContent = contentDiv.textContent;
        
        const editCancel = this.translate('edit.cancel', 'Cancel');
        const editSubmit = this.translate('edit.submit', 'Save');
        
        const editForm = document.createElement('div');
        editForm.className = 'comment-edit-form';
        editForm.innerHTML = `
            <div class="comment-input-wrapper">
                <textarea class="comment-textarea">${this.escapeHtml(currentContent)}</textarea>
            </div>
            <div class="comment-form-actions">
                <button type="button" class="btn btn-outline-secondary btn-sm" onclick="this.closest('.comment-edit-form').remove(); this.closest('.comment-item').querySelector('.comment-content').style.display = 'block'">
                    ${editCancel}
                </button>
                <button type="button" class="btn btn-accent btn-sm" onclick="window.commentSystem.updateComment(${commentId})">
                    <i class="bi bi-check-lg" aria-hidden="true"></i><span>${editSubmit}</span>
                </button>
            </div>
        `;
        
        contentDiv.style.display = 'none';
        contentDiv.parentNode.insertBefore(editForm, contentDiv.nextSibling);
        
        const textarea = editForm.querySelector('.comment-textarea');
        if (textarea) {
            textarea.focus();
            textarea.setSelectionRange(textarea.value.length, textarea.value.length);
        }
    }
    
    async updateComment(commentId) {
        const container = document.getElementById(this.containerId);
        const commentItem = container.querySelector(`.comment-item[data-comment-id="${commentId}"]`);
        if (!commentItem) return;
        
        const editForm = commentItem.querySelector('.comment-edit-form');
        const textarea = editForm.querySelector('.comment-textarea');
        const content = textarea.value.trim();
        
        if (!content) {
            this.notify(this.translate('alerts.content_required', 'Please enter a comment.'), 'warning');
            return;
        }
        
        try {
            const response = await fetch(`/api/comments/${commentId}`, {
                method: 'PUT',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({
                    content: content
                })
            });
            
            const data = await response.json();
            
            if (data.success) {
                this.loadComments();
            } else {
                const errorDetail = data.error || this.translate('alerts.unknown_error', 'Unknown error');
                this.notify(`${this.translate('alerts.update_error', 'Failed to update comment.')} ${errorDetail}`, 'danger');
            }
        } catch (error) {
            console.error('Error updating comment:', error);
            this.notify(this.translate('alerts.update_error', 'Failed to update comment.'), 'danger');
        }
    }
    
    async deleteComment(commentId) {
        const confirmed = typeof window.ptConfirm === 'function'
            ? await window.ptConfirm(this.translate('actions.confirm_delete', 'Delete this comment?'), { danger: true })
            : window.confirm(this.translate('actions.confirm_delete', 'Delete this comment?'));
        if (!confirmed) {
            return;
        }
        
        try {
            const response = await fetch(`/api/comments/${commentId}`, {
                method: 'DELETE'
            });
            
            const data = await response.json();
            
            if (data.success) {
                this.loadComments();
            } else {
                const errorDetail = data.error || this.translate('alerts.unknown_error', 'Unknown error');
                this.notify(`${this.translate('alerts.delete_error', 'Failed to delete comment.')} ${errorDetail}`, 'danger');
            }
        } catch (error) {
            console.error('Error deleting comment:', error);
            this.notify(this.translate('alerts.delete_error', 'Failed to delete comment.'), 'danger');
        }
    }
    
    async handleMentionInput(e) {
        const textarea = e.target;
        const cursorPos = textarea.selectionStart;
        const textBeforeCursor = textarea.value.substring(0, cursorPos);
        const lastAtIndex = textBeforeCursor.lastIndexOf('@');

        if (lastAtIndex === -1) {
            this.hideMentionSuggestions();
            return;
        }

        // Nur Mentions am aktuellen Cursor (kein @ mit Leerzeichen dazwischen)
        const textAfterAt = textBeforeCursor.substring(lastAtIndex + 1);
        if (/\s/.test(textAfterAt)) {
            this.hideMentionSuggestions();
            return;
        }

        // Direkt ab "@" Vorschläge zeigen (Suche + 2–3 Treffer)
        await this.showMentionSuggestions(textarea, textAfterAt, lastAtIndex);
    }
    
    async showMentionSuggestions(textarea, query, atIndex) {
        const container = textarea.closest('.comment-input-wrapper');
        if (!container) return;
        
        let suggestionsDiv = container.querySelector('.comment-mention-suggestions');
        if (!suggestionsDiv) {
            suggestionsDiv = document.createElement('div');
            suggestionsDiv.className = 'comment-mention-suggestions';
            container.appendChild(suggestionsDiv);
        }

        const cacheKey = query || '__all__';
        if (!this.mentionCache[cacheKey]) {
            try {
                const response = await fetch(`/api/comments/users/search?q=${encodeURIComponent(query || '')}&limit=3`);
                const data = await response.json();
                this.mentionCache[cacheKey] = data.users || [];
            } catch (error) {
                console.error('Error loading users:', error);
                this.mentionCache[cacheKey] = [];
            }
        }
        
        const users = (this.mentionCache[cacheKey] || []).slice(0, 3);
        
        if (users.length === 0) {
            suggestionsDiv.innerHTML = `<div class="comment-mention-item is-empty">${this.translate('mentions.no_results', 'No users found')}</div>`;
        } else {
            suggestionsDiv.innerHTML = users.map((user, index) => `
                <div class="comment-mention-item ${index === 0 ? 'selected' : ''}"
                     data-user-name="${this.escapeHtml(user.mention)}"
                     onclick="window.commentSystem.insertMention('${this.escapeHtml(user.mention).replace(/'/g, "\\'")}', ${atIndex})">
                    <div class="mention-name">${this.escapeHtml(user.name)}</div>
                    <div class="mention-email">${this.escapeHtml(user.email)}</div>
                </div>
            `).join('');
        }
        
        suggestionsDiv.classList.add('active');
        this.selectedMentionIndex = 0;
        this.mentionAtPosition = atIndex;
    }
    
    hideMentionSuggestions() {
        document.querySelectorAll('.comment-mention-suggestions').forEach(div => {
            div.classList.remove('active');
        });
    }
    
    insertMention(mentionText, atIndex) {
        const container = document.getElementById(this.containerId);
        const textarea = container.querySelector('.comment-textarea:focus') || 
                        container.querySelector('.comment-textarea');
        if (!textarea) return;
        
        const textBefore = textarea.value.substring(0, atIndex);
        const textAfter = textarea.value.substring(textarea.selectionStart);
        const newText = textBefore + mentionText + ' ' + textAfter;
        
        textarea.value = newText;
        const newCursorPos = atIndex + mentionText.length + 1;
        textarea.setSelectionRange(newCursorPos, newCursorPos);
        textarea.focus();
        
        this.hideMentionSuggestions();
    }
    
    handleMentionKeydown(e) {
        const suggestionsDiv = document.querySelector('.comment-mention-suggestions.active');
        if (!suggestionsDiv) return;
        
        const items = suggestionsDiv.querySelectorAll('.comment-mention-item');
        if (items.length === 0) return;
        
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            this.selectedMentionIndex = Math.min(this.selectedMentionIndex + 1, items.length - 1);
            this.updateMentionSelection(items);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            this.selectedMentionIndex = Math.max(this.selectedMentionIndex - 1, 0);
            this.updateMentionSelection(items);
        } else if (e.key === 'Enter' && !e.ctrlKey) {
            e.preventDefault();
            const selectedItem = items[this.selectedMentionIndex];
            if (selectedItem) {
                const mentionText = selectedItem.dataset.userName;
                this.insertMention(mentionText, this.mentionAtPosition);
            }
        } else if (e.key === 'Escape') {
            this.hideMentionSuggestions();
        }
    }
    
    updateMentionSelection(items) {
        items.forEach((item, index) => {
            if (index === this.selectedMentionIndex) {
                item.classList.add('selected');
            } else {
                item.classList.remove('selected');
            }
        });
    }
    
    updateCommentCount(count) {
        const container = document.getElementById(this.containerId);
        const countElement = container.querySelector('.comment-count');
        if (countElement) {
            let label;
            if (count === 0) {
                label = this.translate('header.count_zero', 'No comments');
            } else if (count === 1) {
                label = this.translate('header.count_one', '1 comment');
            } else {
                label = this.translate('header.count_other', '{count} comments', { count });
            }
            countElement.textContent = label;
        }
    }
    
    escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }
}

// Globale Instanz für Zugriff von onclick-Handlern
window.CommentSystem = CommentSystem;
window.commentSystem = null;

