(function () {
  const app = document.getElementById('kanbanBoardApp');
  if (!app || !window.KANBAN_BOARD) return;

  const board = window.KANBAN_BOARD;
  board.lists = board.lists || [];
  board.labels = board.labels || [];
  board.custom_fields = board.custom_fields || [];

  const canEdit = app.dataset.canEdit === '1';
  const canManage = app.dataset.canManage === '1';
  const shareToken = (app.dataset.shareToken || board.share_token || '').trim();
  const isShare = app.dataset.isShare === '1' || Boolean(shareToken);
  const shareScope = (app.dataset.shareScope || board.share_scope || 'board').trim();
  const sharedListId = Number(app.dataset.sharedListId || board.shared_list_id || 0) || null;
  const sharedCardId = Number(app.dataset.sharedCardId || board.shared_card_id || 0) || null;
  const boardId = board.id;
  const i18n = window.KANBAN_I18N || {};

  const collapsedListStorageKey = `kanban_collapsed_lists_${boardId}`;
  function getCollapsedListIds() {
    try {
      const raw = localStorage.getItem(collapsedListStorageKey);
      return new Set(raw ? JSON.parse(raw) : []);
    } catch (_) {
      return new Set();
    }
  }
  function setCollapsedListIds(set) {
    try {
      localStorage.setItem(collapsedListStorageKey, JSON.stringify(Array.from(set)));
    } catch (_) {

    }
  }
  const collapsedListIds = getCollapsedListIds();
  let currentCardId = null;
  let currentCardDetail = null;
  const checklistFilterState = new Map();

  function applyCoverAmbientColor(coverEl) {
    if (!coverEl) return;
    coverEl.style.backgroundColor = '';
    const img = coverEl.querySelector('img');
    if (!img) return;
    const sample = () => {
      try {
        if (!img.naturalWidth || !img.naturalHeight) return;
        const canvas = document.createElement('canvas');
        canvas.width = 16;
        canvas.height = 16;
        const ctx = canvas.getContext('2d');
        if (!ctx) return;
        ctx.drawImage(img, 0, 0, 16, 16);
        const data = ctx.getImageData(0, 0, 16, 16).data;
        let r = 0, g = 0, b = 0, count = 0;
        for (let i = 0; i < data.length; i += 4) {
          if (data[i + 3] < 32) continue;
          r += data[i];
          g += data[i + 1];
          b += data[i + 2];
          count += 1;
        }
        if (!count) return;
        coverEl.style.backgroundColor = `rgb(${Math.round(r / count)}, ${Math.round(g / count)}, ${Math.round(b / count)})`;
      } catch (_) {

      }
    };
    if (img.complete && img.naturalWidth > 0) {
      sample();
    } else {
      img.addEventListener('load', sample, { once: true });
    }
  }
  let checklistItemDueTarget = null;
  let checklistItemAssigneeTarget = null;
  let commentSystem = null;
  let ignoreSSE = false;
  let cardModal = null;
  let lastFocusedCardEl = null;
  const cardSortables = new Map();
  let listsSortable = null;
  let checklistItemSortables = [];
  let lastBoardSig = '';
  let pollTimer = null;
  let sseLive = false;
  let eventSource = null;
  let pageSseHeld = false;

  function holdPageSse() {
    if (pageSseHeld || !window.ptPageSse) return;
    window.ptPageSse.acquire();
    pageSseHeld = true;
  }

  function releasePageSse() {
    if (!pageSseHeld || !window.ptPageSse) return;
    window.ptPageSse.release();
    pageSseHeld = false;
  }

  board.custom_field_categories = board.custom_field_categories || [];

  const listsEl = document.getElementById('kanbanLists');

  function avatarHtml(user, title) {
    if (!user) return '';
    const name = title || user.name || '';
    const url = user.avatar_url || user.profile_picture || '';
    if (window.PrismateamsAvatar) {
      return window.PrismateamsAvatar.renderHtml({
        name,
        initials: user.initials,
        imageUrl: url,
        size: 24,
        title: name,
        alt: name
      });
    }
    const initials = user.initials || '?';
    if (url) {
      return `<img class="kanban-avatar kanban-avatar--img" src="${esc(url)}" alt="${esc(initials)}" title="${esc(name)}" onerror="var s=document.createElement('span');s.className='kanban-avatar';s.title=this.title;s.textContent=this.alt||'?';this.replaceWith(s);">`;
    }
    return `<span class="kanban-avatar" title="${esc(name)}">${esc(initials)}</span>`;
  }

  function isLightHexColor(hex) {
    if (!hex || typeof hex !== 'string') return false;
    let c = hex.trim().replace('#', '');
    if (c.length === 3) c = c[0] + c[0] + c[1] + c[1] + c[2] + c[2];
    if (c.length !== 6) return false;
    const r = parseInt(c.slice(0, 2), 16);
    const g = parseInt(c.slice(2, 4), 16);
    const b = parseInt(c.slice(4, 6), 16);
    if (Number.isNaN(r) || Number.isNaN(g) || Number.isNaN(b)) return false;
    const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
    return lum > 0.6;
  }

  function isColorOnlyLabelName(name) {
    const n = String(name || '').trim();
    if (!n) return true;
    return /^(green|yellow|orange|red|purple|blue|sky|lime|pink|black)_(light|dark)$/i.test(n);
  }

  function labelChipHtml(lb, large) {
    if (isColorOnlyLabelName(lb.name)) {
      return `<span class="kanban-label-chip kanban-label-chip--color-only${large ? ' kanban-label-chip--lg' : ''}" style="background:${esc(lb.color)}" aria-label="${esc(lb.color)}"></span>`;
    }
    const darkText = isLightHexColor(lb.color) ? ' kanban-label-chip--dark-text' : '';
    return `<span class="kanban-label-chip${large ? ' kanban-label-chip--lg' : ''}${darkText}" style="background:${esc(lb.color)}" title="${esc(lb.name)}">${esc(lb.name)}</span>`;
  }

  function formatDueDisplay(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16).replace('T', ' ');
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}, ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function formatChecklistDue(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    if (d.getFullYear() === now.getFullYear()) {
      try {
        const monthStr = d.toLocaleDateString('de-DE', { month: 'short' });
        const cleanMonth = monthStr.endsWith('.') ? monthStr : `${monthStr}.`;
        return `${d.getDate()}. ${cleanMonth}`;
      } catch (_) {
        const months = ['Jan.', 'Feb.', 'März', 'Apr.', 'Mai', 'Juni', 'Juli', 'Aug.', 'Sept.', 'Okt.', 'Nov.', 'Dez.'];
        return `${d.getDate()}. ${months[d.getMonth()]}`;
      }
    }
    return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}`;
  }

  function getChecklistDueState(iso, done) {
    if (!iso) return null;
    if (done) return 'done';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return null;
    const now = new Date();
    if (d.getTime() < now.getTime()) return 'overdue';
    const diffHours = (d.getTime() - now.getTime()) / (1000 * 60 * 60);
    if (diffHours <= 24) return 'soon';
    return 'future';
  }

  function toDatetimeLocalValue(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function toCustomFieldDatetimeLocalValue(raw) {
    if (!raw) return '';
    const s = String(raw).trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return `${s}T00:00`;
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(s)) return s;
    return toDatetimeLocalValue(s);
  }

  function formatCustomFieldDateDisplay(raw) {
    if (!raw) return '';
    const s = String(raw).trim();
    const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (dateOnly) return `${dateOnly[3]}.${dateOnly[2]}.${dateOnly[1]}`;
    const dtMatch = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(s);
    if (dtMatch) return `${dtMatch[3]}.${dtMatch[2]}.${dtMatch[1]}, ${dtMatch[4]}:${dtMatch[5]}`;
    const d = new Date(s);
    if (Number.isNaN(d.getTime())) return s;
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}, ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function createWheelDateTimePicker(rootEl, opts = {}) {
    if (typeof window.createWheelDateTimePicker === 'function') {
      return window.createWheelDateTimePicker(rootEl, {
        ...opts,
        i18n: {
          withTime: i18n.withTime || 'Uhrzeit',
          today: i18n.today || 'Heute',
          delete: i18n.delete || 'Löschen',
          customFieldDone: i18n.customFieldDone || 'Speichern',
          ...(opts.i18n || {}),
        },
      });
    }
    return null;
  }

  function renderBoardMembers() {
    const el = document.getElementById('kanbanBoardMembers');
    if (!el) return;
    const members = board.members || [];
    const maxVisible = 4;
    let topbarHtml = '';
    if (!members.length) {
      topbarHtml = '<span class="text-white-50 small"><i class="bi bi-people"></i></span>';
    } else {
      const visibleMembers = members.slice(0, maxVisible);
      const extraCount = members.length - maxVisible;
      topbarHtml = '<span class="pt-avatar-stack">' + visibleMembers.map((m) => avatarHtml(m)).join('');
      if (extraCount > 0) {
        topbarHtml += `<span class="pt-avatar pt-avatar--24 pt-avatar--more" title="+${extraCount} weitere Personen">+${extraCount}</span>`;
      }
      topbarHtml += '</span>';
    }
    if (board.has_public_board_share) {
      topbarHtml += `<span class="kanban-avatar kanban-avatar--globe" title="${esc(i18n.publicBoardShareActive || 'Board ist extern freigegeben')}"><i class="bi bi-globe2" aria-hidden="true"></i></span>`;
    }
    el.innerHTML = topbarHtml;

    const countEl = document.getElementById('kanbanBoardMembersCount');
    if (countEl) countEl.textContent = String(members.length);

    const noticeEl = document.getElementById('kanbanBoardAccessNotice');
    if (noticeEl) {
      if (board.visibility === 'public') {
        noticeEl.innerHTML = '<i class="bi bi-globe me-1"></i><strong>Öffentliches Board:</strong> Alle Portalsnutzer haben Zugriff.';
      } else if (board.visibility === 'team') {
        const tName = board.team_name || (board.team && board.team.name) || 'Team';
        noticeEl.innerHTML = `<i class="bi bi-people-fill me-1"></i><strong>Team-Board:</strong> Alle Mitglieder von <em>${esc(tName)}</em> haben Zugriff.`;
      } else {
        noticeEl.innerHTML = '<i class="bi bi-lock-fill me-1"></i><strong>Privates Board:</strong> Nur autorisierte Personen haben Zugriff.';
      }
    }

    const listEl = document.getElementById('kanbanBoardMembersList');
    if (listEl) {
      if (!members.length) {
        listEl.innerHTML = '<div class="text-muted small py-2">Keine Mitglieder gefunden.</div>';
      } else {
        listEl.innerHTML = members.map((m) => {
          const roleClass = m.is_owner || m.role === 'owner' ? 'kanban-role-badge--owner'
            : (m.role === 'admin' ? 'kanban-role-badge--admin' : 'kanban-role-badge--member');
          const roleLabel = m.is_owner || m.role === 'owner' ? 'Inhaber'
            : (m.role === 'admin' ? 'Administrator' : 'Mitglied');
          return `
            <div class="kanban-member-menu-item">
              <div class="d-flex align-items-center gap-2 min-w-0 flex-grow-1">
                ${avatarHtml(m)}
                <div class="text-truncate min-w-0 flex-grow-1">
                  <div class="fw-semibold text-truncate" style="font-size: 0.88rem;">${esc(m.name || 'Benutzer')}</div>
                  <div class="small text-muted text-truncate" style="font-size: 0.75rem;">${esc(m.role_label || roleLabel)}</div>
                </div>
              </div>
              <span class="kanban-role-badge ${roleClass}">${esc(roleLabel)}</span>
            </div>
          `;
        }).join('');
      }
    }
  }

  function getModal(elOrId) {
    const el = typeof elOrId === 'string' ? document.getElementById(elOrId) : elOrId;
    if (!el || !window.bootstrap || !bootstrap.Modal) return null;
    return bootstrap.Modal.getOrCreateInstance(el);
  }

  function ensureCardModal() {
    if (!cardModal) cardModal = getModal('kanbanCardModal');
    return cardModal;
  }

  function resetCardMoreMenu() {
    const moreBtn = document.getElementById('cardMoreMenuBtn');
    if (!moreBtn) return;
    if (window.bootstrap && bootstrap.Dropdown) {
      const dd = bootstrap.Dropdown.getInstance(moreBtn);
      if (dd) {
        try { dd.hide(); } catch (_) {}
        try { dd.dispose(); } catch (_) {}
      }
    }
    moreBtn.classList.remove('show');
    moreBtn.setAttribute('aria-expanded', 'false');
    const menu = moreBtn.parentElement?.querySelector('.dropdown-menu');
    if (menu) {
      menu.classList.remove('show');
      menu.removeAttribute('data-popper-placement');
      menu.style.removeProperty('position');
      menu.style.removeProperty('inset');
      menu.style.removeProperty('margin');
      menu.style.removeProperty('transform');
    }
  }

  const cardModalEl = document.getElementById('kanbanCardModal');
  if (cardModalEl) {
    cardModalEl.addEventListener('shown.bs.modal', () => {
      syncCardDescriptionCollapse();
    });
    cardModalEl.addEventListener('hide.bs.modal', () => {
      resetCardMoreMenu();
      if (cardModalEl.contains(document.activeElement)) {
        try { document.activeElement.blur(); } catch (_) {}
      }
    });
    cardModalEl.addEventListener('hidden.bs.modal', async () => {
      resetCardMoreMenu();
      const closedCardId = currentCardId;
      currentCardId = null;
      currentCardDetail = null;
      if (commentSystem) {
        commentSystem = null;
        window.commentSystem = null;
      }
      const clRoot = document.getElementById('cardChecklists');
      if (clRoot) clRoot.innerHTML = '';
      const attRoot = document.getElementById('cardAttachments');
      if (attRoot) attRoot.innerHTML = '';
      const actRoot = document.getElementById('kanbanCardActivity');
      if (actRoot) actRoot.innerHTML = '';
      const coverEl = document.getElementById('cardModalCover');
      if (coverEl) coverEl.innerHTML = '';
      const commentsRoot = document.getElementById('kanbanCardComments');
      if (commentsRoot) {
        const commentsList = commentsRoot.querySelector('.comments-list');
        if (commentsList) {
          commentsList.innerHTML = '';
          commentsList.classList.add('is-empty');
        }
      }
      const hadLastFocus = Boolean(lastFocusedCardEl);
      if (lastFocusedCardEl) {
        try { lastFocusedCardEl.focus({ preventScroll: true }); } catch (_) {}
        lastFocusedCardEl = null;
      }
      await refreshBoard();
      if (hadLastFocus && closedCardId && (!document.activeElement || document.activeElement === document.body)) {
        const refreshedCardEl = listsEl?.querySelector(`.kanban-card[data-card-id="${closedCardId}"]`);
        if (refreshedCardEl) {
          try { refreshedCardEl.focus({ preventScroll: true }); } catch (_) {}
        }
      }
    });
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function isPortalHref(u) {
    const val = String(u == null ? '' : u).trim();
    if (!val || val === '#') return false;
    if (val.startsWith('/') && !val.startsWith('//')) return true;
    try {
      const parsed = new URL(val, window.location.origin);
      return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && parsed.origin === window.location.origin;
    } catch (_) {
      return false;
    }
  }

  function safeUrl(u) {
    const val = String(u == null ? '' : u).replace(/[\u0000-\u001f\u007f]/g, '').trim();
    if (!val || val === '#') return '#';
    if (/^https?:\/\//i.test(val)) return val;
    if (val.startsWith('/') && !val.startsWith('//')) return val;
    return '#';
  }

  function notify(message, category) {
    const msg = String(message || '');
    if (typeof window.showAppBanner === 'function') {
      window.showAppBanner(msg, category || 'info');
    } else {
      window.alert(msg);
    }
  }

  async function askConfirm(message, options) {
    if (typeof window.ptConfirm === 'function') {
      return window.ptConfirm(message, options || {});
    }
    return window.confirm(String(message || ''));
  }

  async function askPrompt(message, defaultValue, options) {
    if (typeof window.ptPrompt === 'function') {
      return window.ptPrompt(message, Object.assign({ defaultValue: defaultValue || '' }, options || {}));
    }
    return window.prompt(String(message || ''), defaultValue != null ? String(defaultValue) : '');
  }

  async function api(url, opts) {
    const headers = {
      'Content-Type': 'application/json',
      'X-Requested-With': 'XMLHttpRequest',
      ...((opts && opts.headers) || {}),
    };
    if (shareToken) headers['X-Share-Token'] = shareToken;
    const res = await fetch(url, {
      headers,
      ...opts,
      body: opts && opts.body && typeof opts.body !== 'string'
        ? JSON.stringify(opts.body)
        : (opts && opts.body),
    });
    let data = {};
    try {
      data = await res.json();
    } catch (_) {
      data = {};
    }
    if (!res.ok) {
      const err = new Error((data && data.error) || ('HTTP ' + res.status));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function findList(id) {
    return (board.lists || []).find((l) => l.id === id);
  }

  function findCard(id) {
    for (const l of board.lists || []) {
      const c = (l.cards || []).find((x) => x.id === id);
      if (c) return c;
    }
    return null;
  }

  function fieldTypeIcon(type) {
    if (type === 'select') return 'bi-list-ul';
    if (type === 'date') return 'bi-calendar3';
    if (type === 'time') return 'bi-clock';
    if (type === 'checkbox') return 'bi-check2-square';
    return 'bi-fonts';
  }

  function fieldTypeLabel(type) {
    const map = {
      text: i18n.typeText || 'Freitext',
      select: i18n.typeSelect || 'Dropdown',
      date: i18n.typeDate || 'Datum',
      time: i18n.typeTime || 'Uhrzeit',
      checkbox: i18n.typeCheckbox || 'Haken',
    };
    return map[type] || type;
  }

  function customFieldInputHtml(field, value, readonly) {
    const val = value == null ? '' : String(value);
    const ph = esc(field.placeholder || '');
    const disabled = readonly ? 'disabled' : '';
    const data = `data-field-id="${field.id}" data-field-type="${esc(field.field_type)}"`;
    if (field.field_type === 'select') {
      const placeholder = i18n.customFieldSelect || 'Auswählen …';
      const displayLabel = val || placeholder;
      const opts = (field.options || []).map((o) =>
        `<li><button type="button" class="dropdown-item${o === val ? ' active' : ''}" data-cf-select-opt="${esc(o)}">${esc(o)}</button></li>`
      ).join('');
      return `<div class="dropdown kanban-cf-select-wrap w-100">
        <button type="button"
                class="btn btn-sm kanban-card-list-select kanban-cf-select-btn dropdown-toggle w-100 justify-content-between"
                data-bs-toggle="dropdown"
                data-bs-popper-config='{"strategy":"fixed"}'
                aria-expanded="false"
                ${disabled}>
          <span class="text-truncate">${esc(displayLabel)}</span>
        </button>
        <ul class="dropdown-menu kanban-pill-menu kanban-cf-pill-menu">
          <li><button type="button" class="dropdown-item${!val ? ' active' : ''}" data-cf-select-opt="">${esc(placeholder)}</button></li>
          ${opts}
        </ul>
        <input type="hidden" ${data} value="${esc(val)}">
      </div>`;
    }
    if (field.field_type === 'date') {
      const placeholder = i18n.datePlaceholder || 'Datum wählen …';
      const displayLabel = formatCustomFieldDateDisplay(val) || placeholder;
      return `<div class="dropdown kanban-cf-date-wrap w-100">
        <button type="button"
                class="btn btn-sm kanban-card-list-select kanban-cf-select-btn dropdown-toggle w-100 justify-content-between"
                data-bs-toggle="dropdown"
                data-bs-auto-close="outside"
                data-bs-popper-config='{"strategy":"fixed"}'
                aria-expanded="false"
                ${disabled}>
          <span class="text-truncate">${esc(displayLabel)}</span>
        </button>
        <div class="dropdown-menu kanban-pill-menu kanban-cf-date-menu">
          <div class="kanban-cf-date-wheel-root"></div>
        </div>
        <input type="hidden" ${data} value="${esc(val)}">
      </div>`;
    }
    if (field.field_type === 'time') {
      const displayLabel = val || '--:--';
      return `<div class="dropdown kanban-cf-time-wrap w-100">
        <button type="button"
                class="btn btn-sm kanban-card-list-select kanban-cf-select-btn dropdown-toggle w-100 justify-content-between"
                data-bs-toggle="dropdown"
                data-bs-auto-close="outside"
                data-bs-popper-config='{"strategy":"fixed"}'
                aria-expanded="false"
                ${disabled}>
          <span class="text-truncate">${esc(displayLabel)}</span>
        </button>
        <div class="dropdown-menu kanban-pill-menu kanban-cf-time-menu">
          <div class="kanban-cf-time-wheel-root"></div>
        </div>
        <input type="hidden" ${data} value="${esc(val)}">
      </div>`;
    }
    if (field.field_type === 'checkbox') {
      const checked = val === 'true' || val === '1' ? 'checked' : '';
      return `<input type="checkbox" class="form-check-input" ${data} ${checked} ${disabled}>`;
    }
    return `<input type="text" class="form-control form-control-sm kanban-pill-input" ${data} value="${esc(val)}" placeholder="${ph}" ${disabled} autocomplete="off">`;
  }

  let cfEditMode = false;

  function updateCardCustomFieldsEditBtn() {
    const btn = document.getElementById('cardCustomFieldsEditBtn');
    if (!btn) return;
    if (cfEditMode) {
      btn.innerHTML = `<i class="bi bi-check-lg me-1"></i>${esc(i18n.customFieldDone || 'Fertig')}`;
    } else {
      btn.innerHTML = `<i class="bi bi-pencil me-1"></i>${esc(i18n.customFieldEdit || 'Bearbeiten')}`;
    }
  }

  document.getElementById('cardCustomFieldsEditBtn')?.addEventListener('click', () => {
    cfEditMode = !cfEditMode;
    updateCardCustomFieldsEditBtn();
    if (currentCardDetail) renderCardCustomFields(currentCardDetail);
  });

  function renderCardCustomFields(card) {
    const section = document.getElementById('cardCustomFields');
    const grid = document.getElementById('cardCustomFieldsGrid');
    const fields = (card && card.custom_fields) || [];
    if (!section || !grid) return;
    section.hidden = false;
    updateCardCustomFieldsEditBtn();
    const values = (card && card.custom_field_values) || {};
    const fieldsHtml = fields.length
      ? fields.map((f) => {
          const v = values[String(f.id)] ?? values[f.id] ?? '';
          return `<div class="kanban-custom-field" data-cf-id="${f.id}">
            <label class="kanban-custom-field__label">
              <i class="bi ${fieldTypeIcon(f.field_type)}"></i> ${esc(f.label)}
              ${f.card_id ? `<span class="kanban-cf-local-badge">${esc(i18n.customFieldLocal || 'Nur diese Karte')}</span>` : ''}
            </label>
            <div class="kanban-custom-field__row">
              ${customFieldInputHtml(f, v, !canEdit)}
              ${canEdit && cfEditMode ? `<button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-remove-cf="${f.id}" title="${esc(i18n.delete || 'Löschen')}"><i class="bi bi-x-lg"></i></button>` : ''}
            </div>
          </div>`;
        }).join('')
      : `<p class="text-muted small mb-2">${esc(i18n.customFieldCardEmpty || 'Noch keine Felder auf dieser Karte.')}</p>`;
    const actions = canEdit && (cfEditMode || !fields.length)
      ? `<div class="d-flex flex-wrap gap-2 mb-2">
          <button type="button" class="btn btn-sm mod-pill-btn" id="cardInsertFieldsBtn"><i class="bi bi-plus-lg me-1"></i>${esc(i18n.customFieldInsert || 'Felder einfügen')}</button>
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" id="cardLocalFieldBtn"><i class="bi bi-input-cursor-text me-1"></i>${esc(i18n.customFieldCreateLocal || 'Feld für diese Karte')}</button>
        </div>`
      : '';
    grid.innerHTML = actions + fieldsHtml;
    if (!canEdit) return;
    grid.querySelectorAll('[data-field-id]').forEach((el) => {
      el.addEventListener('change', () => saveCustomFieldValue(el));
    });
    grid.querySelectorAll('[data-cf-select-opt]').forEach((optBtn) => {
      optBtn.addEventListener('click', () => {
        const wrap = optBtn.closest('.kanban-cf-select-wrap');
        if (!wrap) return;
        const hidden = wrap.querySelector('input[type="hidden"][data-field-id]');
        const labelSpan = wrap.querySelector('.kanban-cf-select-btn .text-truncate');
        const nextVal = optBtn.getAttribute('data-cf-select-opt') || '';
        if (labelSpan) {
          labelSpan.textContent = nextVal || (i18n.customFieldSelect || 'Auswählen …');
        }
        wrap.querySelectorAll('[data-cf-select-opt]').forEach((b) => {
          b.classList.toggle('active', b === optBtn);
        });
        if (hidden) {
          hidden.value = nextVal;
          saveCustomFieldValue(hidden);
        }
      });
    });
    grid.querySelectorAll('.kanban-cf-date-wrap').forEach((wrap) => {
      const toggleBtn = wrap.querySelector('.kanban-cf-select-btn');
      const labelSpan = wrap.querySelector('.kanban-cf-select-btn .text-truncate');
      const wheelRoot = wrap.querySelector('.kanban-cf-date-wheel-root');
      const hidden = wrap.querySelector('input[type="hidden"][data-field-id]');
      if (!wheelRoot || !hidden) return;
      const closeDropdown = () => {
        if (toggleBtn && window.bootstrap && bootstrap.Dropdown) {
          bootstrap.Dropdown.getOrCreateInstance(toggleBtn).hide();
        }
      };
      const picker = createWheelDateTimePicker(wheelRoot, {
        initialValue: hidden.value,
        showFooter: true,
        onApply: (val) => {
          hidden.value = val;
          if (labelSpan) labelSpan.textContent = formatCustomFieldDateDisplay(val) || (i18n.datePlaceholder || 'Datum wählen …');
          closeDropdown();
          saveCustomFieldValue(hidden);
        },
        onClear: () => {
          hidden.value = '';
          if (labelSpan) labelSpan.textContent = i18n.datePlaceholder || 'Datum wählen …';
          closeDropdown();
          saveCustomFieldValue(hidden);
        },
      });
      toggleBtn?.addEventListener('shown.bs.dropdown', () => {
        picker?.setValue(hidden.value);
        picker?.snapNow();
      });
    });
    grid.querySelectorAll('.kanban-cf-time-wrap').forEach((wrap) => {
      const toggleBtn = wrap.querySelector('.kanban-cf-select-btn');
      const labelSpan = wrap.querySelector('.kanban-cf-select-btn .text-truncate');
      const wheelRoot = wrap.querySelector('.kanban-cf-time-wheel-root');
      const hidden = wrap.querySelector('input[type="hidden"][data-field-id]');
      if (!wheelRoot || !hidden) return;
      const closeDropdown = () => {
        if (toggleBtn && window.bootstrap && bootstrap.Dropdown) {
          bootstrap.Dropdown.getOrCreateInstance(toggleBtn).hide();
        }
      };
      const picker = createWheelDateTimePicker(wheelRoot, {
        timeOnly: true,
        initialValue: hidden.value,
        showFooter: true,
        onApply: (val) => {
          hidden.value = val;
          if (labelSpan) labelSpan.textContent = val || '--:--';
          closeDropdown();
          saveCustomFieldValue(hidden);
        },
        onClear: () => {
          hidden.value = '';
          if (labelSpan) labelSpan.textContent = '--:--';
          closeDropdown();
          saveCustomFieldValue(hidden);
        },
      });
      toggleBtn?.addEventListener('shown.bs.dropdown', () => {
        picker?.setValue(hidden.value);
        picker?.snapNow();
      });
    });
    grid.querySelectorAll('[data-remove-cf]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const fieldId = Number(btn.getAttribute('data-remove-cf'));
        const field = fields.find((f) => f.id === fieldId);
        if (!field) return;
        if (!(await askConfirm(i18n.customFieldRemoveConfirm || 'Feld von Karte entfernen?'))) return;
        try {
          if (field.card_id) {
            const r = await api(`/kanban/api/custom-fields/${fieldId}`, { method: 'DELETE' });
            if (r.card) {
              currentCardDetail = r.card;
              openCard(currentCardId);
            } else {
              openCard(currentCardId);
            }
          } else {
            const r = await api(`/kanban/api/cards/${currentCardId}/custom-fields/enable/${fieldId}`, { method: 'DELETE' });
            if (r.card) {
              currentCardDetail = r.card;
              renderCardCustomFields(r.card);
            }
          }
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    document.getElementById('cardInsertFieldsBtn')?.addEventListener('click', () => openInsertFieldsModal(card));
    document.getElementById('cardLocalFieldBtn')?.addEventListener('click', () => openLocalFieldForm());
  }

  function openInsertFieldsModal(card) {
    const enabled = new Set((card.enabled_field_ids || (card.custom_fields || []).filter((f) => !f.card_id).map((f) => f.id)));
    const cats = board.custom_field_categories || [];
    const fields = board.custom_fields || [];
    const root = document.getElementById('kanbanInsertFieldsList');
    if (!root) return;
    if (!fields.length) {
      root.innerHTML = `<p class="text-muted small">${esc(i18n.customFieldEmpty || 'Noch keine Felder.')}</p>`;
    } else {
      const uncategorized = fields.filter((f) => !f.category_id);
      const blocks = [];
      cats.forEach((cat) => {
        const catFields = fields.filter((f) => f.category_id === cat.id);
        if (!catFields.length) return;
        blocks.push(`<div class="kanban-cf-insert-cat"><div class="kanban-cf-insert-cat__title">${esc(cat.name)}</div>
          ${catFields.map((f) => insertFieldRow(f, enabled.has(f.id))).join('')}</div>`);
      });
      if (uncategorized.length) {
        blocks.push(`<div class="kanban-cf-insert-cat"><div class="kanban-cf-insert-cat__title">${esc(i18n.customFieldUncategorized || 'Ohne Kategorie')}</div>
          ${uncategorized.map((f) => insertFieldRow(f, enabled.has(f.id))).join('')}</div>`);
      }
      root.innerHTML = blocks.join('') || `<p class="text-muted small">${esc(i18n.customFieldEmpty || 'Noch keine Felder.')}</p>`;
    }
    root.querySelectorAll('[data-enable-cf]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          const r = await api(`/kanban/api/cards/${currentCardId}/custom-fields/enable`, {
            method: 'POST',
            body: { field_id: Number(btn.getAttribute('data-enable-cf')) },
          });
          if (r.card) {
            currentCardDetail = r.card;
            getModal('kanbanInsertFieldsModal')?.hide();
            renderCardCustomFields(r.card);
          }
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    getModal('kanbanInsertFieldsModal')?.show();
  }

  function insertFieldRow(f, already) {
    return `<div class="kanban-cf-insert-row">
      <i class="bi ${fieldTypeIcon(f.field_type)}"></i>
      <span>${esc(f.label)}</span>
      ${already
        ? `<span class="small text-muted">${esc(i18n.customFieldAlready || 'Bereits eingefügt')}</span>`
        : `<button type="button" class="btn btn-sm mod-pill-btn" data-enable-cf="${f.id}">${esc(i18n.customFieldInsert || 'Einfügen')}</button>`}
    </div>`;
  }

  function syncLocalFieldOptionsVisibility() {
    const type = document.getElementById('kanbanLocalFieldType')?.value;
    const wrap = document.getElementById('kanbanLocalFieldOptionsWrap');
    if (wrap) wrap.hidden = type !== 'select';
  }

  function openLocalFieldForm() {
    if (!currentCardId) return;
    const form = document.getElementById('kanbanLocalFieldForm');
    if (form) form.reset();
    syncLocalFieldOptionsVisibility();
    const modalEl = document.getElementById('kanbanLocalFieldModal');
    if (modalEl && !modalEl.dataset.boundFocus) {
      modalEl.dataset.boundFocus = '1';
      modalEl.addEventListener('shown.bs.modal', () => {
        document.getElementById('kanbanLocalFieldLabel')?.focus();
      });
    }
    getModal('kanbanLocalFieldModal')?.show();
  }

  document.getElementById('kanbanLocalFieldType')?.addEventListener('change', syncLocalFieldOptionsVisibility);

  document.getElementById('kanbanLocalFieldForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!currentCardId) return;
    const label = (document.getElementById('kanbanLocalFieldLabel')?.value || '').trim();
    const fieldType = document.getElementById('kanbanLocalFieldType')?.value || 'text';
    const options = document.getElementById('kanbanLocalFieldOptions')?.value || '';
    if (!label) return;
    try {
      const r = await api(`/kanban/api/cards/${currentCardId}/custom-fields`, {
        method: 'POST',
        body: { label, field_type: fieldType, options },
      });
      getModal('kanbanLocalFieldModal')?.hide();
      if (r.card) {
        currentCardDetail = r.card;
        renderCardCustomFields(r.card);
      }
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  async function saveCustomFieldValue(el) {
    if (!currentCardId) return;
    const fieldId = Number(el.getAttribute('data-field-id'));
    const value = el.type === 'checkbox' ? (el.checked ? 'true' : 'false') : el.value;
    try {
      const r = await api(`/kanban/api/cards/${currentCardId}/custom-field-values`, {
        method: 'PUT',
        body: { field_id: fieldId, value },
      });
      if (r.card) {
        currentCardDetail = r.card;
        upsertCardLocal(r.card);
      }
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  }

  function showNewChecklistForm() {
    const clRoot = document.getElementById('cardChecklists');
    if (!clRoot || !currentCardId) return;
    let form = clRoot.querySelector('.kanban-new-checklist-form');
    if (!form) {
      form = document.createElement('form');
      form.className = 'kanban-new-checklist-form kanban-checklist';
      form.innerHTML = `
        <input class="form-control form-control-sm kanban-pill-input" name="title" maxlength="200"
               placeholder="${esc(i18n.checklistName || 'Checklistenname (optional)')}" autocomplete="off">
        <div class="d-flex gap-2 mt-2">
          <button type="submit" class="btn btn-sm btn-accent mod-pill-btn">${esc(i18n.add || 'Hinzufügen')}</button>
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-cancel-new-cl>${esc(i18n.cancel || 'Abbrechen')}</button>
        </div>`;
      clRoot.prepend(form);
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const titleInput = form.querySelector('input[name=title]');
        const title = (titleInput && titleInput.value || '').trim() || 'Checkliste';
        try {
          await api(`/kanban/api/cards/${currentCardId}/checklists`, { method: 'POST', body: { title } });
          openCard(currentCardId);
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
      form.querySelector('[data-cancel-new-cl]')?.addEventListener('click', () => form.remove());
    }
    const input = form.querySelector('input[name=title]');
    if (input) {
      input.focus();
      input.select();
    }
  }

  function setCustomFields(fields) {
    board.custom_fields = fields || [];
    if (currentCardDetail) renderCardCustomFields(currentCardDetail);
  }

  function setCustomFieldCategories(cats) {
    board.custom_field_categories = cats || [];
  }

  function renderCustomFieldsManageList() {
    const root = document.getElementById('kanbanCustomFieldsList');
    const catRoot = document.getElementById('kanbanCfCategoriesList');
    if (catRoot) {
      const cats = board.custom_field_categories || [];
      catRoot.innerHTML = cats.map((c) => `
        <div class="kanban-cf-cat-row" data-cat-id="${c.id}">
          <span class="fw-semibold">${esc(c.name)}</span>
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-del-cat="${c.id}"><i class="bi bi-trash"></i></button>
        </div>`).join('') || `<p class="text-muted small mb-0">${esc(i18n.customFieldNoCategories || 'Noch keine Kategorien.')}</p>`;
      catRoot.querySelectorAll('[data-del-cat]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          if (!(await askConfirm(i18n.customFieldDeleteCategory || 'Kategorie löschen?'))) return;
          try {
            await api(`/kanban/api/custom-field-categories/${btn.getAttribute('data-del-cat')}`, { method: 'DELETE' });
            const r = await api(`/kanban/api/boards/${boardId}/custom-field-categories`);
            setCustomFieldCategories(r.categories || []);
            fillCategorySelect();
            renderCustomFieldsManageList();
          } catch (err) {
            notify(err.message || 'Fehler');
          }
        });
      });
    }
    if (!root) return;
    const fields = board.custom_fields || [];
    const cats = board.custom_field_categories || [];
    const catName = (id) => {
      const c = cats.find((x) => x.id === id);
      return c ? c.name : (i18n.customFieldUncategorized || 'Ohne Kategorie');
    };
    if (!fields.length) {
      root.innerHTML = `<p class="text-muted small mb-0">${esc(i18n.customFieldEmpty || 'Noch keine Felder.')}</p>`;
      const defSection = document.getElementById('kanbanBoardDefaultFieldsSection');
      if (defSection) defSection.hidden = true;
      return;
    }
    const defSection = document.getElementById('kanbanBoardDefaultFieldsSection');
    if (defSection) defSection.hidden = false;
    const defList = document.getElementById('kanbanBoardDefaultFieldsList');
    if (defList) {
      const lists = board.lists || [];
      const commonIds = new Set(
        fields
          .filter((f) => lists.length > 0 && lists.every((l) => (l.default_custom_field_ids || []).map(Number).includes(f.id)))
          .map((f) => f.id)
      );
      defList.innerHTML = fields.map((f) => `
        <label class="form-check d-flex align-items-center gap-2 py-1 m-0">
          <input class="form-check-input" type="checkbox" value="${f.id}" ${commonIds.has(f.id) ? 'checked' : ''}>
          <span><i class="bi ${fieldTypeIcon(f.field_type)} me-1"></i>${esc(f.label)}</span>
        </label>`).join('');
    }
    root.innerHTML = fields.map((f) => `
      <div class="kanban-cf-manage-row" data-field-id="${f.id}">
        <i class="bi ${fieldTypeIcon(f.field_type)}"></i>
        <div class="kanban-cf-manage-row__meta">
          <div class="fw-semibold">${esc(f.label)}</div>
          <div class="kanban-cf-manage-row__type">${esc(fieldTypeLabel(f.field_type))} · ${esc(catName(f.category_id))}</div>
        </div>
        <div class="kanban-cf-manage-row__actions">
          <button type="button" class="btn btn-sm mod-pill-btn" data-edit-cf="${f.id}">${esc(i18n.rename || 'Bearbeiten')}</button>
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-del-cf="${f.id}">${esc(i18n.delete || 'Löschen')}</button>
        </div>
      </div>`).join('');
    root.querySelectorAll('[data-edit-cf]').forEach((btn) => {
      btn.addEventListener('click', () => startCustomFieldEdit(Number(btn.getAttribute('data-edit-cf'))));
    });
    root.querySelectorAll('[data-del-cf]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (!(await askConfirm(i18n.customFieldDeleteConfirm || 'Feld löschen?'))) return;
        try {
          const r = await api(`/kanban/api/custom-fields/${btn.getAttribute('data-del-cf')}`, { method: 'DELETE' });
          setCustomFields(r.custom_fields);
          renderCustomFieldsManageList();
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
  }

  document.getElementById('kanbanBoardDefaultFieldsSave')?.addEventListener('click', async () => {
    const defList = document.getElementById('kanbanBoardDefaultFieldsList');
    if (!defList) return;
    const fieldIds = Array.from(defList.querySelectorAll('input[type="checkbox"]:checked')).map((cb) => Number(cb.value));
    try {
      const r = await api(`/kanban/api/boards/${boardId}/default-custom-fields`, {
        method: 'PUT',
        body: { field_ids: fieldIds },
      });
      const savedIds = r.field_ids || fieldIds;
      (board.lists || []).forEach((l) => {
        l.default_custom_field_ids = savedIds;
      });
      notify(i18n.customFieldDefaultAllListsSaved || 'Standard-Felder für alle Listen gespeichert.');
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  function fillCategorySelect() {
    const sel = document.getElementById('kanbanCfCategory');
    if (!sel) return;
    const cur = sel.value;
    sel.innerHTML = `<option value="">${esc(i18n.customFieldUncategorized || 'Ohne Kategorie')}</option>`
      + (board.custom_field_categories || []).map((c) =>
        `<option value="${c.id}">${esc(c.name)}</option>`
      ).join('');
    if (cur) sel.value = cur;
  }

  function resetCustomFieldForm() {
    const form = document.getElementById('kanbanCustomFieldForm');
    if (form) form.reset();
    const idEl = document.getElementById('kanbanCfEditId');
    if (idEl) idEl.value = '';
    const submit = document.getElementById('kanbanCfSubmit');
    if (submit) submit.textContent = i18n.customFieldAdd || 'Hinzufügen';
    document.getElementById('kanbanCfCancelEdit')?.toggleAttribute('hidden', true);
    fillCategorySelect();
    syncCustomFieldOptionsVisibility();
  }

  function startCustomFieldEdit(fieldId) {
    const field = (board.custom_fields || []).find((f) => f.id === fieldId);
    if (!field) return;
    document.getElementById('kanbanCfEditId').value = String(field.id);
    document.getElementById('kanbanCfLabel').value = field.label || '';
    document.getElementById('kanbanCfType').value = field.field_type || 'text';
    document.getElementById('kanbanCfOptions').value = (field.options || []).join('\n');
    fillCategorySelect();
    const catSel = document.getElementById('kanbanCfCategory');
    if (catSel) catSel.value = field.category_id ? String(field.category_id) : '';
    const submit = document.getElementById('kanbanCfSubmit');
    if (submit) submit.textContent = i18n.customFieldSave || 'Speichern';
    document.getElementById('kanbanCfCancelEdit')?.toggleAttribute('hidden', false);
    syncCustomFieldOptionsVisibility();
    document.getElementById('kanbanCfLabel')?.focus();
  }

  function syncCustomFieldOptionsVisibility() {
    const type = document.getElementById('kanbanCfType')?.value;
    const wrap = document.getElementById('kanbanCfOptionsWrap');
    if (wrap) wrap.hidden = type !== 'select';
  }

  function openCustomFieldsModal() {
    renderCustomFieldsManageList();
    resetCustomFieldForm();
    getModal('kanbanCustomFieldsModal')?.show();
  }

  function destroyChecklistItemSortables() {
    checklistItemSortables.forEach((inst) => {
      try { inst.destroy(); } catch (_) { }
    });
    checklistItemSortables = [];
  }

  function destroySortables() {
    cardSortables.forEach((inst) => {
      try { inst.destroy(); } catch (_) { }
    });
    cardSortables.clear();
    if (listsSortable) {
      try { listsSortable.destroy(); } catch (_) { }
      listsSortable = null;
    }
    destroyChecklistItemSortables();
  }

  function htmlToElement(html) {
    const tpl = document.createElement('template');
    tpl.innerHTML = String(html || '').trim();
    return tpl.content.firstElementChild;
  }

  function cardSignature(card) {
    const cl = card.checklist || {};
    const cover = card.cover || {};
    const labels = (card.labels || []).map((lb) => `${lb.id}:${lb.color}:${lb.name || ''}`).join(',');
    const assignees = (card.assignees || []).map((a) => `${a.id}:${a.name || ''}:${a.avatar_url || a.profile_picture || ''}`).join(',');
    return [
      card.id,
      card.title || '',
      card.completed ? 1 : 0,
      card.due_date || '',
      cl.done || 0,
      cl.total || 0,
      cl.next_due || '',
      card.comment_count || 0,
      card.attachment_count || 0,
      card.vote_count || 0,
      card.poll_text || '',
      cover.preview_url || cover.url || '',
      card.group_id || '',
      labels,
      assignees,
    ].join('\x1f');
  }

  function boardRenderSignature(lists) {
    return (lists || []).map((list) => {
      const groups = (list.groups || []).map((g) => `${g.id}:${g.title || ''}:${g.position || 0}:${g.is_collapsed ? 1 : 0}`).join('\x1e');
      const cards = (list.cards || []).map(cardSignature).join('\x1e');
      return `${list.id}\x1f${list.title || ''}\x1f${list.new_cards_position || 'bottom'}\x1f${groups}\x1f${cards}`;
    }).join('\x1d');
  }

  function isBoardBusy() {
    return ignoreSSE
      || document.hidden
      || !!(listsEl && listsEl.querySelector('.sortable-chosen, .sortable-ghost'));
  }

  function cardHtml(card) {
    const labels = (card.labels || []).map((lb) => labelChipHtml(lb)).join('');
    const cover = card.cover && card.cover.is_image
      ? `<div class="kanban-card__cover"><img src="${esc(card.cover.preview_url || card.cover.url)}" alt="" loading="lazy" decoding="async"></div>`
      : '';
    const cl = card.checklist || {};
    const meta = [];
    if (card.due_date) {
      meta.push(`<span class="kanban-card__due" title="${esc(formatDueDisplay(card.due_date))}"><i class="bi bi-calendar3"></i> ${esc(formatChecklistDue(card.due_date))}</span>`);
    }
    if (cl.total) {
      if (cl.next_due) {
        const clDueState = getChecklistDueState(cl.next_due, false);
        const cls = clDueState ? `kanban-card__due kanban-card__due--${clDueState}` : 'kanban-card__due';
        meta.push(`<span class="${cls}" title="${esc(formatDueDisplay(cl.next_due))}"><i class="bi bi-check2-square"></i> ${cl.done}/${cl.total} &bull; <i class="bi bi-clock"></i> ${esc(formatChecklistDue(cl.next_due))}</span>`);
      } else {
        meta.push(`<span><i class="bi bi-check2-square"></i> ${cl.done}/${cl.total}</span>`);
      }
    }
    if (card.comment_count) meta.push(`<span><i class="bi bi-chat"></i> ${card.comment_count}</span>`);
    if (card.attachment_count) meta.push(`<span><i class="bi bi-paperclip"></i> ${card.attachment_count}</span>`);
    if (card.poll_text || card.vote_count) meta.push(`<span><i class="bi bi-hand-thumbs-up"></i> ${card.vote_count || 0}</span>`);
    const avatars = (card.assignees || []).map((a) => avatarHtml(a)).join('');
    return `<div class="kanban-card${card.completed ? ' is-completed' : ''}${card.is_template ? ' is-template' : ''}" data-card-id="${card.id}" role="button" tabindex="0">
      ${cover}
      ${labels ? `<div class="kanban-card__labels">${labels}</div>` : ''}
      <div class="kanban-card__title-row">
        <span class="kanban-card__complete-icon" aria-hidden="true"><i class="bi ${card.completed ? 'bi-check-circle-fill' : 'bi-circle'}"></i></span>
        <div class="kanban-card__title">${esc(card.title)}</div>
      </div>
      ${card.is_template ? `<div class="kanban-card__template-badge"><i class="bi bi-card-heading me-1"></i>${esc(i18n.cardIsTemplateBadge || 'Diese Karte ist eine Vorlage')}</div>` : ''}
      ${card.poll_text ? `<div class="kanban-card__poll-preview">${esc(card.poll_text)}</div>` : ''}
      <div class="kanban-card__footer">${meta.join('')}<div class="kanban-card__avatars">${avatars}</div></div>
    </div>`;
  }

  function groupHtml(group, groupCards) {
    const cardsHtml = (groupCards || []).map(cardHtml).join('');
    const isCollapsed = !!group.is_collapsed;
    const menu = canEdit
      ? `<div class="dropdown kanban-card-group__menu">
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost kanban-card-group__menu-btn" data-bs-toggle="dropdown" data-bs-popper-config='{"strategy":"fixed"}' aria-label="${esc(i18n.more || 'Optionen')}">
            <i class="bi bi-three-dots"></i>
          </button>
          <ul class="dropdown-menu dropdown-menu-end shadow-sm">
            <li><button type="button" class="dropdown-item" data-group-rename="${group.id}"><i class="bi bi-pencil me-2"></i>${esc(i18n.rename || 'Umbenennen')}</button></li>
            <li><hr class="dropdown-divider"></li>
            <li><button type="button" class="dropdown-item text-danger" data-group-delete="${group.id}"><i class="bi bi-trash me-2"></i>${esc(i18n.deleteGroup || 'Gruppe auflösen')}</button></li>
          </ul>
        </div>`
      : '';
    return `<div class="kanban-card-group${isCollapsed ? ' is-collapsed' : ''}" data-group-id="${group.id}">
      <div class="kanban-card-group__head" data-group-toggle="${group.id}" role="button" tabindex="0" aria-expanded="${!isCollapsed}" title="${esc(isCollapsed ? (i18n.groupExpand || 'Gruppe aufklappen') : (i18n.groupCollapse || 'Gruppe zuklappen'))}">
        <i class="bi bi-chevron-${isCollapsed ? 'right' : 'down'} kanban-card-group__chevron" aria-hidden="true"></i>
        <span class="kanban-card-group__title text-truncate${canEdit ? ' is-editable' : ''}" data-group-title="${group.id}" title="${esc(group.title)}">${esc(group.title)}</span>
        <span class="kanban-card-group__count">${(groupCards || []).length}</span>
        ${menu}
      </div>
      <div class="kanban-card-group__cards" data-group-cards="${group.id}" data-list-id="${group.list_id}">${cardsHtml}</div>
    </div>`;
  }

  function listHtml(list) {
    const groups = list.groups || [];
    const groupIds = new Set(groups.map((g) => g.id));
    const allCards = list.cards || [];
    const groupsHtml = groups.map((g) => groupHtml(g, allCards.filter((c) => c.group_id === g.id))).join('');
    const ungroupedCards = allCards.filter((c) => !c.group_id || !groupIds.has(c.group_id));
    const ungroupedHtml = ungroupedCards.map(cardHtml).join('');
    const isCollapsed = collapsedListIds.has(list.id);
    const cardPosPref = (list.new_cards_position || 'bottom') === 'top' ? 'top' : 'bottom';
    const menu = canEdit
      ? `<div class="dropdown kanban-list-menu">
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-bs-toggle="dropdown" aria-label="Listenaktionen">
            <i class="bi bi-three-dots"></i>
          </button>
          <ul class="dropdown-menu dropdown-menu-end shadow">
            ${shareScope === 'board' ? `
            <li><button type="button" class="dropdown-item" data-list-move-left="${list.id}"><i class="bi bi-arrow-left me-2"></i>${esc(i18n.moveListLeft || 'Nach links verschieben')}</button></li>
            <li><button type="button" class="dropdown-item" data-list-move-right="${list.id}"><i class="bi bi-arrow-right me-2"></i>${esc(i18n.moveListRight || 'Nach rechts verschieben')}</button></li>
            ` : ''}
            <li><button type="button" class="dropdown-item" data-list-create-group="${list.id}"><i class="bi bi-folder-plus me-2"></i>${esc(i18n.createGroup || 'Gruppe erstellen')}</button></li>
            <li><button type="button" class="dropdown-item" data-list-default-fields="${list.id}"><i class="bi bi-ui-checks-grid me-2"></i>${esc(i18n.listDefaultFields || 'Standard-Felder')}</button></li>
            <li><hr class="dropdown-divider"></li>
            <li><h6 class="dropdown-header">${esc(i18n.newCardsPosHeader || 'Neue Karten einfügen')}</h6></li>
            <li><button type="button" class="dropdown-item${cardPosPref === 'top' ? ' active' : ''}" data-list-card-pos="${list.id}" data-pos="top" aria-current="${cardPosPref === 'top' ? 'true' : 'false'}"><i class="bi bi-${cardPosPref === 'top' ? 'check2' : 'arrow-bar-up'} me-2"></i>${esc(i18n.newCardsTop || 'Ganz oben')}</button></li>
            <li><button type="button" class="dropdown-item${cardPosPref === 'bottom' ? ' active' : ''}" data-list-card-pos="${list.id}" data-pos="bottom" aria-current="${cardPosPref === 'bottom' ? 'true' : 'false'}"><i class="bi bi-${cardPosPref === 'bottom' ? 'check2' : 'arrow-bar-down'} me-2"></i>${esc(i18n.newCardsBottom || 'Ganz unten')}</button></li>
            ${!isShare ? `
            <li><hr class="dropdown-divider"></li>
            ${canManage ? `<li><button type="button" class="dropdown-item" data-list-share="${list.id}"><i class="bi bi-share me-2"></i>${esc(i18n.shareList || 'Liste freigeben')}</button></li>` : ''}
            <li><button type="button" class="dropdown-item" data-list-copy="${list.id}"><i class="bi bi-copy me-2"></i>${esc(i18n.copyList || 'Liste kopieren…')}</button></li>
            <li><button type="button" class="dropdown-item" data-list-move="${list.id}"><i class="bi bi-arrow-right-circle me-2"></i>${esc(i18n.moveList || 'Liste verschieben…')}</button></li>
            ` : ''}
            ${shareScope === 'board' ? `
            <li><hr class="dropdown-divider"></li>
            <li><button type="button" class="dropdown-item" data-list-rename="${list.id}">${esc(i18n.rename || 'Umbenennen')}</button></li>
            <li><button type="button" class="dropdown-item text-danger" data-list-delete="${list.id}">${esc(i18n.delete || 'Löschen')}</button></li>
            ` : ''}
          </ul>
        </div>`
      : '';
    const footer = canEdit
      ? `<div class="kanban-list-col__footer">
          <button type="button" class="btn mod-pill-btn w-100 text-start kanban-add-card-btn" data-list-id="${list.id}">
            <i class="bi bi-plus-lg me-1"></i>${esc(i18n.addCard || 'Karte hinzufügen')}
          </button>
          <form class="kanban-add-card-form mt-2" data-list-id="${list.id}" hidden>
            <input class="form-control form-control-sm kanban-pill-input mb-2" name="title" placeholder="${esc(i18n.cardTitle || 'Kartentitel')}" autocomplete="off">
            <div class="d-flex gap-2">
              <button type="submit" class="btn btn-sm btn-accent mod-pill-btn">${esc(i18n.addCard || 'Hinzufügen')}</button>
              <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost kanban-cancel-add-card"><i class="bi bi-x-lg"></i></button>
            </div>
          </form>
        </div>`
      : '';
    return `<div class="kanban-list-col${isCollapsed ? ' is-collapsed' : ''}" data-list-id="${list.id}">
      <div class="kanban-list-col__head">
        <span class="kanban-list-col__title text-truncate${canEdit ? ' is-editable' : ''}" data-list-title="${list.id}" title="${esc(list.title)}">${esc(list.title)}</span>
        <div class="d-flex align-items-center gap-1 flex-shrink-0">
          <span class="kanban-list-col__count">${(list.cards || []).length}</span>
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost kanban-list-collapse-btn p-0" data-list-collapse="${list.id}" title="Liste einklappen" aria-label="Liste einklappen">
            <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
              <path fill-rule="evenodd" d="M1 8a.5.5 0 0 1 .5-.5h5.793L5.146 5.354a.5.5 0 1 1 .708-.708l3 3a.5.5 0 0 1 0 .708l-3 3a.5.5 0 0 1-.708-.708L7.293 8.5H1.5A.5.5 0 0 1 1 8zm14 0a.5.5 0 0 0-.5-.5H8.707l2.147-2.146a.5.5 0 0 0-.708-.708l-3 3a.5.5 0 0 0 0 .708l3 3a.5.5 0 0 0 .708-.708L8.707 8.5H14.5a.5.5 0 0 0 .5-.5z"/>
            </svg>
          </button>
          ${menu}
        </div>
      </div>
      <div class="kanban-list-col__collapsed-view" data-list-expand="${list.id}" role="button" tabindex="0" title="Liste aufklappen: ${esc(list.title)}">
        <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost kanban-list-expand-btn p-0" data-list-expand="${list.id}" title="Liste aufklappen" aria-label="Liste aufklappen">
          <i class="bi bi-arrow-left-right"></i>
        </button>
        <div class="kanban-list-col__collapsed-body">
          <span class="kanban-list-col__collapsed-title">${esc(list.title)}</span>
          <span class="kanban-list-col__collapsed-count">${(list.cards || []).length}</span>
        </div>
      </div>
      <div class="kanban-list-col__cards" data-list-cards="${list.id}">
        <div class="kanban-list-col__groups" data-list-groups="${list.id}">${groupsHtml}</div>
        <div class="kanban-list-col__ungrouped${groups.length ? ' has-groups' : ''}" data-list-ungrouped="${list.id}" data-list-id="${list.id}">${ungroupedHtml}</div>
      </div>
      ${footer}
    </div>`;
  }

  function addListColumnHtml() {
    if (!canEdit || shareScope !== 'board') return '';
    return `<div class="kanban-add-list-wrap" id="kanbanAddListWrap">
      <button type="button" class="btn kanban-add-list-btn" id="kanbanShowAddList">
        <i class="bi bi-plus-lg me-1"></i>${esc(i18n.addList || 'Liste hinzufügen')}
      </button>
      <form class="kanban-add-list-form" id="kanbanAddListForm" hidden>
        <input class="form-control kanban-pill-input" id="kanbanListName" name="title" placeholder="${esc(i18n.listName || 'Listenname')}" autocomplete="off">
        <div class="d-flex gap-2 mt-2">
          <button type="submit" class="btn btn-accent mod-pill-btn">${esc(i18n.addList || 'Liste hinzufügen')}</button>
          <button type="button" class="btn mod-pill-btn mod-pill-btn--ghost" id="kanbanCancelAddList"><i class="bi bi-x-lg"></i></button>
        </div>
      </form>
    </div>`;
  }

  function cardSortableOptions() {
    return {
      group: 'kanban-cards',
      draggable: '.kanban-card',
      animation: 200,
      ghostClass: 'opacity-50',
      delay: 200,
      delayOnTouchOnly: true,
      touchStartThreshold: 5,
      onEnd: async (evt) => {
        const cardId = Number(evt.item.dataset.cardId);
        const listId = Number(evt.to.dataset.listId || evt.to.dataset.listCards || evt.to.dataset.listUngrouped);
        const groupId = evt.to.dataset.groupCards ? Number(evt.to.dataset.groupCards) : null;
        const position = evt.newIndex;
        ignoreSSE = true;
        try {
          const data = await api(`/kanban/api/boards/${boardId}/cards/move`, {
            method: 'POST',
            body: { card_id: cardId, list_id: listId, group_id: groupId, position },
          });
          if (data.card) upsertCardLocal(data.card);
          lastBoardSig = boardRenderSignature(board.lists);
        } catch (err) {
          notify(err.message || 'Verschieben fehlgeschlagen');
          await refreshBoard();
        } finally {
          ignoreSSE = false;
        }
      },
    };
  }

  function ensureCardSortable(container) {
    if (!canEdit || !window.Sortable || !container) return;
    const key = container.dataset.groupCards
      ? `group:${container.dataset.groupCards}`
      : (container.dataset.listUngrouped ? `list:${container.dataset.listUngrouped}` : '');
    if (!key || cardSortables.has(key)) return;
    cardSortables.set(key, Sortable.create(container, cardSortableOptions()));
  }

  function ensureListsSortable() {
    if (!canEdit || !window.Sortable || listsSortable) return;
    listsSortable = Sortable.create(listsEl, {
      animation: 200,
      direction: 'horizontal',
      ghostClass: 'opacity-50',
      handle: '.kanban-list-col__head',
      draggable: '.kanban-list-col',
      filter: '.kanban-add-list-wrap',
      delay: 200,
      delayOnTouchOnly: true,
      touchStartThreshold: 5,
      onEnd: async () => {
        const order = Array.from(listsEl.querySelectorAll('.kanban-list-col')).map((el) => Number(el.dataset.listId));
        ignoreSSE = true;
        try {
          await api(`/kanban/api/boards/${boardId}/lists/reorder`, { method: 'POST', body: { order } });
          board.lists.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
          lastBoardSig = boardRenderSignature(board.lists);
          syncListMoveButtons();
        } catch (err) {
          notify(err.message || 'Sortieren fehlgeschlagen');
          await refreshBoard();
        } finally {
          ignoreSSE = false;
        }
      },
    });
  }

  function syncListMoveButtons() {
    const cols = Array.from(listsEl.querySelectorAll('.kanban-list-col'));
    cols.forEach((col, idx) => {
      const leftBtn = col.querySelector('[data-list-move-left]');
      const rightBtn = col.querySelector('[data-list-move-right]');
      if (leftBtn) leftBtn.disabled = idx === 0;
      if (rightBtn) rightBtn.disabled = idx === cols.length - 1;
    });
  }

  async function moveListByOffset(listId, delta) {
    if (!canEdit || !board.lists || board.lists.length < 2) return;
    const idx = board.lists.findIndex((l) => l.id === listId);
    const targetIdx = idx + delta;
    if (idx < 0 || targetIdx < 0 || targetIdx >= board.lists.length) return;
    const reordered = board.lists.slice();
    const [moved] = reordered.splice(idx, 1);
    reordered.splice(targetIdx, 0, moved);
    const order = reordered.map((l) => l.id);
    board.lists = reordered;
    renderBoard();
    ignoreSSE = true;
    try {
      await api(`/kanban/api/boards/${boardId}/lists/reorder`, { method: 'POST', body: { order } });
      lastBoardSig = boardRenderSignature(board.lists);
    } catch (err) {
      notify(err.message || 'Sortieren fehlgeschlagen');
      refreshBoard();
    }
    ignoreSSE = false;
  }

  let defaultFieldsTargetListId = null;
  function openListDefaultFieldsModal(listId) {
    if (!canEdit) return;
    const list = findList(listId);
    if (!list) return;
    defaultFieldsTargetListId = listId;
    const titleEl = document.getElementById('kanbanListDefaultFieldsTitle');
    const bodyEl = document.getElementById('kanbanListDefaultFieldsBody');
    if (titleEl) titleEl.textContent = `${i18n.listDefaultFields || 'Standard-Felder für neue Karten'} · ${list.title}`;
    if (bodyEl) {
      const fields = board.custom_fields || [];
      const selected = new Set((list.default_custom_field_ids || []).map((x) => Number(x)));
      if (!fields.length) {
        bodyEl.innerHTML = `<p class="text-muted small mb-0">${esc(i18n.listDefaultFieldsEmpty || 'Noch keine eigenen Board-Felder definiert.')}</p>`;
      } else {
        bodyEl.innerHTML = fields.map((f) => `
          <label class="form-check d-flex align-items-center gap-2 mb-0">
            <input type="checkbox" class="form-check-input mt-0" value="${f.id}" ${selected.has(Number(f.id)) ? 'checked' : ''}>
            <span>${esc(f.label)}</span>
          </label>`).join('');
      }
    }
    getModal('kanbanListDefaultFieldsModal')?.show();
  }

  document.getElementById('kanbanListDefaultFieldsSave')?.addEventListener('click', async () => {
    if (!canEdit || !defaultFieldsTargetListId) return;
    const bodyEl = document.getElementById('kanbanListDefaultFieldsBody');
    const saveBtn = document.getElementById('kanbanListDefaultFieldsSave');
    const fieldIds = bodyEl
      ? Array.from(bodyEl.querySelectorAll('input[type="checkbox"]:checked')).map((cb) => Number(cb.value))
      : [];
    if (saveBtn) saveBtn.disabled = true;
    try {
      const r = await api(`/kanban/api/lists/${defaultFieldsTargetListId}`, {
        method: 'PATCH',
        body: { default_custom_field_ids: fieldIds },
      });
      if (r.list) {
        const list = findList(defaultFieldsTargetListId);
        if (list) list.default_custom_field_ids = r.list.default_custom_field_ids || [];
      }
      getModal('kanbanListDefaultFieldsModal')?.hide();
    } catch (err) {
      notify(err.message || 'Fehler');
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  });

  function pruneCardSortables() {
    cardSortables.forEach((inst, key) => {
      const selector = key.startsWith('group:')
        ? `[data-group-cards="${key.slice(6)}"]`
        : `[data-list-ungrouped="${key.slice(5)}"]`;
      if (listsEl.querySelector(selector)) return;
      try { inst.destroy(); } catch (_) { }
      cardSortables.delete(key);
    });
  }

  function bindListInteractions() {
    listsEl.querySelectorAll('[data-list-ungrouped], [data-group-cards]').forEach((container) => ensureCardSortable(container));
    pruneCardSortables();
    ensureListsSortable();
    syncListMoveButtons();
  }

  function patchCardNode(el, card) {
    const next = htmlToElement(cardHtml(card));
    if (!next) return;
    if (el.className !== next.className) el.className = next.className;
    if (el.innerHTML !== next.innerHTML) el.innerHTML = next.innerHTML;
  }

  function patchCards(container, cards) {
    const desired = cards || [];
    const existing = new Map();
    container.querySelectorAll('.kanban-card').forEach((el) => {
      existing.set(String(el.dataset.cardId), el);
    });
    existing.forEach((el, id) => {
      if (!desired.some((c) => String(c.id) === id)) el.remove();
    });
    desired.forEach((card, index) => {
      let el = container.querySelector(`.kanban-card[data-card-id="${card.id}"]`);
      if (!el) {
        el = htmlToElement(cardHtml(card));
        const ref = container.querySelectorAll('.kanban-card')[index];
        if (ref) container.insertBefore(el, ref);
        else container.appendChild(el);
      } else {
        patchCardNode(el, card);
        const nodes = container.querySelectorAll('.kanban-card');
        if (nodes[index] !== el) {
          const ref = nodes[index] || null;
          container.insertBefore(el, ref);
        }
      }
    });
  }

  function patchListCol(col, list) {
    const titleEl = col.querySelector(`[data-list-title="${list.id}"]`);
    if (titleEl && titleEl.textContent !== (list.title || '')) {
      titleEl.textContent = list.title || '';
    }
    const countEl = col.querySelector('.kanban-list-col__count');
    if (countEl) countEl.textContent = String((list.cards || []).length);
    const collapsedTitleEl = col.querySelector('.kanban-list-col__collapsed-title');
    if (collapsedTitleEl && collapsedTitleEl.textContent !== (list.title || '')) {
      collapsedTitleEl.textContent = list.title || '';
    }
    const collapsedCountEl = col.querySelector('.kanban-list-col__collapsed-count');
    if (collapsedCountEl) collapsedCountEl.textContent = String((list.cards || []).length);
    const posPref = (list.new_cards_position || 'bottom') === 'top' ? 'top' : 'bottom';
    col.querySelectorAll('[data-list-card-pos]').forEach((btn) => {
      const btnPos = btn.getAttribute('data-pos') === 'top' ? 'top' : 'bottom';
      const isActive = btnPos === posPref;
      btn.classList.toggle('active', isActive);
      btn.setAttribute('aria-current', isActive ? 'true' : 'false');
      const icon = btn.querySelector('i.bi');
      if (icon) {
        icon.className = `bi bi-${isActive ? 'check2' : (btnPos === 'top' ? 'arrow-bar-up' : 'arrow-bar-down')} me-2`;
      }
    });
    const groups = list.groups || [];
    const groupIds = new Set(groups.map((g) => g.id));
    const allCards = list.cards || [];
    const groupsWrap = col.querySelector(`[data-list-groups="${list.id}"]`);
    if (groupsWrap) {
      const desiredGroupIds = groups.map((g) => String(g.id));
      groupsWrap.querySelectorAll('.kanban-card-group').forEach((el) => {
        if (!desiredGroupIds.includes(el.dataset.groupId)) el.remove();
      });
      groups.forEach((group, idx) => {
        const gCards = allCards.filter((c) => c.group_id === group.id);
        let gEl = groupsWrap.querySelector(`.kanban-card-group[data-group-id="${group.id}"]`);
        if (!gEl) {
          gEl = htmlToElement(groupHtml(group, gCards));
          const ref = groupsWrap.querySelectorAll('.kanban-card-group')[idx] || null;
          groupsWrap.insertBefore(gEl, ref);
        } else {
          gEl.classList.toggle('is-collapsed', !!group.is_collapsed);
          const headEl = gEl.querySelector('.kanban-card-group__head');
          if (headEl) headEl.setAttribute('aria-expanded', String(!group.is_collapsed));
          const chev = gEl.querySelector('.kanban-card-group__chevron');
          if (chev) chev.className = `bi bi-chevron-${group.is_collapsed ? 'right' : 'down'} kanban-card-group__chevron`;
          const gTitleEl = gEl.querySelector('.kanban-card-group__title');
          if (gTitleEl && gTitleEl.textContent !== (group.title || '')) gTitleEl.textContent = group.title || '';
          const gCountEl = gEl.querySelector('.kanban-card-group__count');
          if (gCountEl) gCountEl.textContent = String(gCards.length);
          const gCardsEl = gEl.querySelector(`[data-group-cards="${group.id}"]`);
          if (gCardsEl) patchCards(gCardsEl, gCards);
          const existingNodes = groupsWrap.querySelectorAll('.kanban-card-group');
          if (existingNodes[idx] !== gEl) {
            groupsWrap.insertBefore(gEl, existingNodes[idx] || null);
          }
        }
      });
    }
    const ungroupedEl = col.querySelector(`[data-list-ungrouped="${list.id}"]`);
    if (ungroupedEl) {
      ungroupedEl.classList.toggle('has-groups', groups.length > 0);
      patchCards(ungroupedEl, allCards.filter((c) => !c.group_id || !groupIds.has(c.group_id)));
    }
  }

  function renderSharedCardView() {
    if (!board.shared_card) return;
    listsEl.innerHTML = `<div class="kanban-shared-card-stage">
      <div class="kanban-list-col kanban-shared-card-col">
        <div class="kanban-list-col__cards">${cardHtml(board.shared_card)}</div>
      </div>
    </div>`;
  }

  function patchBoard() {
    if (shareScope === 'card' && board.shared_card) {
      renderSharedCardView();
      return true;
    }
    const lists = board.lists || [];
    const sig = boardRenderSignature(lists);
    if (sig === lastBoardSig && listsEl.querySelector('.kanban-list-col')) {
      return false;
    }

    const scrollLeft = listsEl.scrollLeft;
    const listScrolls = {};
    listsEl.querySelectorAll('[data-list-cards]').forEach((el) => {
      listScrolls[el.dataset.listCards] = el.scrollTop;
    });

    const desiredIds = lists.map((l) => String(l.id));
    listsEl.querySelectorAll('.kanban-list-col').forEach((el) => {
      if (!desiredIds.includes(el.dataset.listId)) el.remove();
    });

    let addWrap = document.getElementById('kanbanAddListWrap');
    lists.forEach((list, index) => {
      let col = listsEl.querySelector(`.kanban-list-col[data-list-id="${list.id}"]`);
      if (!col) {
        col = htmlToElement(listHtml(list));
        const cols = listsEl.querySelectorAll('.kanban-list-col');
        const ref = cols[index] || addWrap;
        if (ref) listsEl.insertBefore(col, ref);
        else listsEl.appendChild(col);
      } else {
        patchListCol(col, list);
        const cols = listsEl.querySelectorAll('.kanban-list-col');
        if (cols[index] !== col) {
          listsEl.insertBefore(col, cols[index] || addWrap);
        }
      }
    });

    addWrap = document.getElementById('kanbanAddListWrap');
    if (canEdit && !addWrap) {
      listsEl.insertAdjacentHTML('beforeend', addListColumnHtml());
    } else if (addWrap && addWrap.nextSibling) {
      listsEl.appendChild(addWrap);
    }

    bindListInteractions();
    lastBoardSig = sig;
    listsEl.scrollLeft = scrollLeft;
    Object.keys(listScrolls).forEach((id) => {
      const el = listsEl.querySelector(`[data-list-cards="${id}"]`);
      if (el) el.scrollTop = listScrolls[id];
    });
    return true;
  }

  function renderBoardFull() {
    const scrollLeft = listsEl.scrollLeft;
    const listScrolls = {};
    listsEl.querySelectorAll('[data-list-cards]').forEach((el) => {
      listScrolls[el.dataset.listCards] = el.scrollTop;
    });
    destroySortables();
    if (shareScope === 'card' && board.shared_card) {
      renderSharedCardView();
      return;
    }
    listsEl.innerHTML = (board.lists || []).map(listHtml).join('') + addListColumnHtml();
    lastBoardSig = boardRenderSignature(board.lists);
    bindListInteractions();
    listsEl.scrollLeft = scrollLeft;
    Object.keys(listScrolls).forEach((id) => {
      const el = listsEl.querySelector(`[data-list-cards="${id}"]`);
      if (el) el.scrollTop = listScrolls[id];
    });
  }

  function renderBoard() {
    let changed = true;
    try {
      changed = patchBoard() !== false;
    } catch (err) {
      console.warn('Kanban incremental render failed', err);
      renderBoardFull();
      changed = true;
    }
    if (changed && typeof applyFilters === 'function') {
      applyFilters();
    }
  }

  function upsertCardLocal(card) {
    if (shareScope === 'card' && board.shared_card && card.id === board.shared_card.id) {
      board.shared_card = Object.assign({}, board.shared_card, card);
    }
    let oldListId = null;
    let oldIndex = -1;
    for (const l of board.lists) {
      const idx = (l.cards || []).findIndex((c) => c.id === card.id);
      if (idx !== -1) {
        oldListId = l.id;
        oldIndex = idx;
      }
      l.cards = (l.cards || []).filter((c) => c.id !== card.id);
    }
    const list = findList(card.list_id);
    if (list) {
      list.cards = list.cards || [];
      const summary = {
        id: card.id,
        list_id: card.list_id,
        group_id: card.group_id ?? null,
        title: card.title,
        description: card.description,
        poll_text: card.poll_text,
        due_date: card.due_date,
        position: card.position,
        archived: card.archived,
        completed: !!card.completed,
        is_template: !!card.is_template,
        cover: card.cover,
        labels: card.labels || [],
        assignees: card.assignees || [],
        checklist: card.checklist || { done: 0, total: 0 },
        attachment_count: card.attachment_count != null ? card.attachment_count : (card.attachments || []).length,
        comment_count: card.comment_count || 0,
        vote_count: card.vote_count || 0,
        voted_by_me: !!card.voted_by_me,
      };
      if (oldListId === card.list_id && oldIndex !== -1) {
        list.cards.splice(Math.min(oldIndex, list.cards.length), 0, summary);
      } else {
        list.cards.push(summary);
        list.cards.sort((a, b) => ((a.position ?? 0) - (b.position ?? 0)) || (a.id - b.id));
      }
    }
    if (currentCardId === card.id) currentCardDetail = Object.assign({}, currentCardDetail || {}, card);
  }

  function showAddListForm() {
    const showAdd = document.getElementById('kanbanShowAddList');
    const addForm = document.getElementById('kanbanAddListForm');
    if (!showAdd || !addForm) return;
    showAdd.hidden = true;
    addForm.hidden = false;
    const input = document.getElementById('kanbanListName');
    if (input) {
      input.value = '';
      setTimeout(() => input.focus(), 0);
    }
  }

  function hideAddListForm() {
    const showAdd = document.getElementById('kanbanShowAddList');
    const addForm = document.getElementById('kanbanAddListForm');
    if (showAdd) showAdd.hidden = false;
    if (addForm) addForm.hidden = true;
  }

  async function submitAddList(title) {
    ignoreSSE = true;
    try {
      const data = await api(`/kanban/api/boards/${boardId}/lists`, {
        method: 'POST',
        body: { title },
      });
      if (data.list) {
        board.lists.push(data.list);
        renderBoard();
        const col = listsEl.querySelector(`.kanban-list-col[data-list-id="${data.list.id}"]`);
        markAppear(col);
      } else {
        notify('Liste konnte nicht erstellt werden');
      }
    } catch (err) {
      notify(err.message || 'Liste konnte nicht erstellt werden');
    }
    ignoreSSE = false;
  }

  async function submitAddCard(listId, title, formEl) {
    ignoreSSE = true;
    let newCardId = null;
    try {
      const data = await api(`/kanban/api/lists/${listId}/cards`, {
        method: 'POST',
        body: { title },
      });
      if (data.card) {
        newCardId = data.card.id;
        const list = findList(listId);
        if (list) {
          list.cards = list.cards || [];
          if ((list.new_cards_position || 'bottom') === 'top') {
            list.cards.unshift(data.card);
          } else {
            list.cards.push(data.card);
          }
        }

        const col = listsEl.querySelector(`.kanban-list-col[data-list-id="${listId}"]`);
        const form = formEl || (col && col.querySelector('.kanban-add-card-form')) || listsEl.querySelector(`.kanban-add-card-form[data-list-id="${listId}"]`);
        const btn = (col && col.querySelector('.kanban-add-card-btn')) || listsEl.querySelector(`.kanban-add-card-btn[data-list-id="${listId}"]`);
        if (form) {
          if (document.activeElement && form.contains(document.activeElement)) {
            try { document.activeElement.blur(); } catch (_) {}
          }
          form.reset();
          const titleInput = form.querySelector('input[name="title"]');
          if (titleInput) titleInput.value = '';
          form.hidden = true;
        }
        if (btn) btn.hidden = false;

        renderBoard();
        const cardEl = listsEl.querySelector(`.kanban-card[data-card-id="${data.card.id}"]`);
        markAppear(cardEl);
        lastFocusedCardEl = cardEl || null;

        const postCol = listsEl.querySelector(`.kanban-list-col[data-list-id="${listId}"]`);
        const postForm = (postCol && postCol.querySelector('.kanban-add-card-form')) || listsEl.querySelector(`.kanban-add-card-form[data-list-id="${listId}"]`);
        const postBtn = (postCol && postCol.querySelector('.kanban-add-card-btn')) || listsEl.querySelector(`.kanban-add-card-btn[data-list-id="${listId}"]`);
        if (postForm) {
          postForm.reset();
          const postInput = postForm.querySelector('input[name="title"]');
          if (postInput) postInput.value = '';
          postForm.hidden = true;
        }
        if (postBtn) postBtn.hidden = false;
      } else {
        notify('Karte konnte nicht erstellt werden');
      }
    } catch (err) {
      notify(err.message || 'Karte konnte nicht erstellt werden');
    }
    ignoreSSE = false;
    if (newCardId) {
      await openCard(newCardId);
    }
  }

  app.addEventListener('error', (e) => {
    if (e.target && e.target.tagName === 'IMG' && e.target.closest('.kanban-card__cover')) {
      const cover = e.target.closest('.kanban-card__cover');
      if (cover) cover.style.display = 'none';
    }
  }, true);

  app.addEventListener('click', async (e) => {
    const titleClickTarget = e.target.closest('[data-list-title]');
    if (titleClickTarget && canEdit && listsEl.contains(titleClickTarget)) {
      e.preventDefault();
      e.stopPropagation();
      const listId = Number(titleClickTarget.getAttribute('data-list-title'));
      const list = findList(listId);
      if (!list) return;

      const input = document.createElement('input');
      input.type = 'text';
      input.className = 'form-control form-control-sm kanban-list-title-input';
      input.value = list.title || '';
      input.maxLength = 200;
      input.setAttribute('aria-label', i18n.listName || 'Listenname');

      let finished = false;
      const restoreSpan = (newTitle) => {
        const span = document.createElement('span');
        span.className = 'kanban-list-col__title text-truncate is-editable';
        span.setAttribute('data-list-title', String(listId));
        span.setAttribute('title', newTitle);
        span.textContent = newTitle;
        input.replaceWith(span);
      };

      const commit = async () => {
        if (finished) return;
        finished = true;
        const nextTitle = (input.value || '').trim();
        if (!nextTitle || nextTitle === (list.title || '')) {
          restoreSpan(list.title || '');
          return;
        }
        restoreSpan(nextTitle);
        try {
          const data = await api(`/kanban/api/lists/${listId}`, { method: 'PATCH', body: { title: nextTitle } });
          if (data.list) {
            list.title = data.list.title;
            renderBoard();
          }
        } catch (err) {
          notify(err.message || 'Fehler');
          renderBoard();
        }
      };

      input.addEventListener('keydown', (ke) => {
        if (ke.key === 'Enter') {
          ke.preventDefault();
          input.blur();
        } else if (ke.key === 'Escape') {
          ke.preventDefault();
          finished = true;
          restoreSpan(list.title || '');
        }
      });
      input.addEventListener('blur', commit);
      input.addEventListener('click', (ce) => ce.stopPropagation());

      titleClickTarget.replaceWith(input);
      input.focus();
      input.select();
      return;
    }

    const defaultFieldsBtn = e.target.closest('[data-list-default-fields]');
    if (defaultFieldsBtn) {
      e.preventDefault();
      openListDefaultFieldsModal(Number(defaultFieldsBtn.getAttribute('data-list-default-fields')));
      return;
    }

    const listCardPosBtn = e.target.closest('[data-list-card-pos]');
    if (listCardPosBtn) {
      e.preventDefault();
      const targetListId = Number(listCardPosBtn.getAttribute('data-list-card-pos'));
      const newPos = listCardPosBtn.getAttribute('data-pos') === 'top' ? 'top' : 'bottom';
      const targetList = findList(targetListId);
      if (targetList) {
        api(`/kanban/api/lists/${targetListId}`, {
          method: 'PATCH',
          body: { new_cards_position: newPos },
        }).then((r) => {
          if (r.list) targetList.new_cards_position = r.list.new_cards_position || newPos;
          else targetList.new_cards_position = newPos;
          renderBoard();
        }).catch((err) => {
          notify(err.message || 'Fehler');
        });
      }
      return;
    }

    const listShareBtn = e.target.closest('[data-list-share]');
    if (listShareBtn) {
      e.preventDefault();
      const targetListId = Number(listShareBtn.getAttribute('data-list-share'));
      openShareModal('links', { scope: 'list', scopeId: targetListId });
      return;
    }

    const listCopyBtn = e.target.closest('[data-list-copy]');
    if (listCopyBtn) {
      e.preventDefault();
      openTransferModal({ kind: 'list', action: 'copy', id: Number(listCopyBtn.getAttribute('data-list-copy')) });
      return;
    }

    const listMoveBtn = e.target.closest('[data-list-move]');
    if (listMoveBtn) {
      e.preventDefault();
      openTransferModal({ kind: 'list', action: 'move', id: Number(listMoveBtn.getAttribute('data-list-move')) });
      return;
    }

    const moveLeftBtn = e.target.closest('[data-list-move-left]');
    if (moveLeftBtn) {
      e.preventDefault();
      moveListByOffset(Number(moveLeftBtn.getAttribute('data-list-move-left')), -1);
      return;
    }

    const moveRightBtn = e.target.closest('[data-list-move-right]');
    if (moveRightBtn) {
      e.preventDefault();
      moveListByOffset(Number(moveRightBtn.getAttribute('data-list-move-right')), 1);
      return;
    }

    const collapseBtn = e.target.closest('[data-list-collapse]');
    if (collapseBtn) {
      e.preventDefault();
      e.stopPropagation();
      const listId = Number(collapseBtn.getAttribute('data-list-collapse'));
      const col = listsEl.querySelector(`.kanban-list-col[data-list-id="${listId}"]`);
      if (col) {
        col.classList.add('is-collapsed');
        collapsedListIds.add(listId);
        setCollapsedListIds(collapsedListIds);
      }
      return;
    }

    const expandTarget = e.target.closest('[data-list-expand]');
    if (expandTarget) {
      e.preventDefault();
      e.stopPropagation();
      const listId = Number(expandTarget.getAttribute('data-list-expand'));
      const col = listsEl.querySelector(`.kanban-list-col[data-list-id="${listId}"]`);
      if (col) {
        col.classList.remove('is-collapsed');
        collapsedListIds.delete(listId);
        setCollapsedListIds(collapsedListIds);
        bindListInteractions();
      }
      return;
    }

    const card = e.target.closest('.kanban-card');
    if (card && listsEl.contains(card) && !e.target.closest('button, a, input, form, select, textarea, label')) {
      lastFocusedCardEl = card;
      openCard(Number(card.dataset.cardId));
      return;
    }

    if (e.target.closest('#kanbanShowAddList')) {
      e.preventDefault();
      showAddListForm();
      return;
    }
    if (e.target.closest('#kanbanCancelAddList')) {
      e.preventDefault();
      hideAddListForm();
      return;
    }

    const addCardBtn = e.target.closest('.kanban-add-card-btn');
    if (addCardBtn) {
      e.preventDefault();
      const footer = addCardBtn.closest('.kanban-list-col__footer');
      const form = footer && footer.querySelector('.kanban-add-card-form');
      if (form) {
        addCardBtn.hidden = true;
        form.hidden = false;
        const input = form.querySelector('input[name="title"]');
        if (input) {
          input.value = '';
          setTimeout(() => input.focus(), 0);
        }
      }
      return;
    }

    if (e.target.closest('.kanban-cancel-add-card')) {
      e.preventDefault();
      const form = e.target.closest('.kanban-add-card-form');
      const footer = form && form.closest('.kanban-list-col__footer');
      const btn = footer && footer.querySelector('.kanban-add-card-btn');
      if (form) {
        form.reset();
        const input = form.querySelector('input[name="title"]');
        if (input) input.value = '';
        form.hidden = true;
      }
      if (btn) btn.hidden = false;
      return;
    }

    const renameListBtn = e.target.closest('[data-list-rename]');
    if (renameListBtn) {
      e.preventDefault();
      const listId = Number(renameListBtn.getAttribute('data-list-rename'));
      const list = findList(listId);
      if (!list) return;
      const name = await askPrompt(i18n.listName || 'Listenname', list.title || '', {
        title: i18n.listName || 'Listenname',
      });
      if (name == null) return;
      const title = name.trim();
      if (!title) return;
      try {
        const data = await api(`/kanban/api/lists/${listId}`, { method: 'PATCH', body: { title } });
        if (data.list) {
          list.title = data.list.title;
          renderBoard();
        }
      } catch (err) {
        notify(err.message || 'Umbenennen fehlgeschlagen');
      }
      return;
    }

    const deleteListBtn = e.target.closest('[data-list-delete]');
    if (deleteListBtn) {
      e.preventDefault();
      const listId = Number(deleteListBtn.getAttribute('data-list-delete'));
      if (!(await askConfirm(i18n.deleteListConfirm || 'Liste und alle Karten löschen?'))) return;
      try {
        await api(`/kanban/api/lists/${listId}`, { method: 'DELETE' });
        board.lists = board.lists.filter((l) => l.id !== listId);
        renderBoard();
      } catch (err) {
        notify(err.message || 'Löschen fehlgeschlagen');
      }
      return;
    }

    const createGroupBtn = e.target.closest('[data-list-create-group]');
    if (createGroupBtn) {
      e.preventDefault();
      const listId = Number(createGroupBtn.getAttribute('data-list-create-group'));
      const list = findList(listId);
      const col = listsEl.querySelector(`.kanban-list-col[data-list-id="${listId}"]`);
      const groupsWrap = col && col.querySelector(`[data-list-groups="${listId}"]`);
      if (!list || !groupsWrap) return;
      let form = groupsWrap.querySelector('.kanban-add-group-form');
      if (!form) {
        form = htmlToElement(`<form class="kanban-add-group-form" data-list-id="${listId}">
          <input class="form-control form-control-sm kanban-pill-input mb-2" name="title" maxlength="200" placeholder="${esc(i18n.groupName || 'Gruppenname')}" autocomplete="off">
          <div class="d-flex gap-2">
            <button type="submit" class="btn btn-sm btn-accent mod-pill-btn">${esc(i18n.add || 'Hinzufügen')}</button>
            <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost kanban-cancel-add-group"><i class="bi bi-x-lg"></i></button>
          </div>
        </form>`);
        groupsWrap.prepend(form);
      }
      const input = form.querySelector('input[name="title"]');
      if (input) {
        input.value = '';
        setTimeout(() => input.focus(), 0);
      }
      return;
    }

    if (e.target.closest('.kanban-cancel-add-group')) {
      e.preventDefault();
      const form = e.target.closest('.kanban-add-group-form');
      if (form) form.remove();
      return;
    }

    const groupTitleClick = e.target.closest('[data-group-title]');
    if (groupTitleClick && canEdit && listsEl.contains(groupTitleClick)) {
      e.preventDefault();
      e.stopPropagation();
      startInlineGroupRename(Number(groupTitleClick.getAttribute('data-group-title')), groupTitleClick);
      return;
    }

    const groupToggleEl = e.target.closest('[data-group-toggle]');
    if (groupToggleEl && !e.target.closest('.kanban-card-group__menu') && !e.target.closest('.kanban-group-title-input')) {
      e.preventDefault();
      const groupId = Number(groupToggleEl.getAttribute('data-group-toggle'));
      let targetGroup = null;
      for (const l of board.lists || []) {
        const found = (l.groups || []).find((g) => g.id === groupId);
        if (found) {
          targetGroup = found;
          break;
        }
      }
      if (!targetGroup) return;
      const nextCollapsed = !targetGroup.is_collapsed;
      targetGroup.is_collapsed = nextCollapsed;
      renderBoard();
      if (canEdit) {
        ignoreSSE = true;
        try {
          await api(`/kanban/api/groups/${groupId}`, {
            method: 'PATCH',
            body: { is_collapsed: nextCollapsed },
          });
        } catch (err) {
          targetGroup.is_collapsed = !nextCollapsed;
          renderBoard();
          notify(err.message || 'Fehler');
        } finally {
          ignoreSSE = false;
        }
      }
      return;
    }

    const renameGroupBtn = e.target.closest('[data-group-rename]');
    if (renameGroupBtn) {
      e.preventDefault();
      const groupId = Number(renameGroupBtn.getAttribute('data-group-rename'));
      const titleEl = listsEl.querySelector(`[data-group-title="${groupId}"]`);
      if (titleEl) {
        startInlineGroupRename(groupId, titleEl);
      }
      return;
    }

    const deleteGroupBtn = e.target.closest('[data-group-delete]');
    if (deleteGroupBtn) {
      e.preventDefault();
      const groupId = Number(deleteGroupBtn.getAttribute('data-group-delete'));
      if (!(await askConfirm(i18n.deleteGroupConfirm || 'Gruppe auflösen? Die Karten bleiben in der Liste erhalten.'))) return;
      ignoreSSE = true;
      try {
        await api(`/kanban/api/groups/${groupId}`, { method: 'DELETE' });
        for (const l of board.lists || []) {
          l.groups = (l.groups || []).filter((g) => g.id !== groupId);
          (l.cards || []).forEach((c) => {
            if (c.group_id === groupId) c.group_id = null;
          });
        }
        renderBoard();
      } catch (err) {
        notify(err.message || 'Löschen fehlgeschlagen');
      } finally {
        ignoreSSE = false;
      }
    }
  });

  app.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      const groupForm = e.target.closest('.kanban-add-group-form');
      if (groupForm) {
        e.preventDefault();
        groupForm.remove();
        return;
      }
      const cardForm = e.target.closest('.kanban-add-card-form');
      if (cardForm) {
        e.preventDefault();
        const footer = cardForm.closest('.kanban-list-col__footer');
        const btn = footer && footer.querySelector('.kanban-add-card-btn');
        cardForm.reset();
        const input = cardForm.querySelector('input[name="title"]');
        if (input) input.value = '';
        cardForm.hidden = true;
        if (btn) {
          btn.hidden = false;
          btn.focus();
        }
        return;
      }
    }
    if (e.key === 'Enter' || e.key === ' ') {
      const expandTarget = e.target.closest('[data-list-expand]');
      if (expandTarget) {
        e.preventDefault();
        expandTarget.click();
        return;
      }
      const groupToggle = e.target.closest('[data-group-toggle]');
      if (groupToggle && !e.target.closest('.kanban-card-group__menu')) {
        e.preventDefault();
        groupToggle.click();
        return;
      }
      const card = e.target.closest('.kanban-card');
      if (card && listsEl.contains(card) && !e.target.closest('button, a, input, form, select, textarea, label')) {
        e.preventDefault();
        lastFocusedCardEl = card;
        openCard(Number(card.dataset.cardId));
      }
    }
  });

  document.addEventListener('show.bs.dropdown', (e) => {
    const col = e.target && e.target.closest && e.target.closest('.kanban-list-col');
    if (col) col.classList.add('has-dropdown-open');
  });
  document.addEventListener('hide.bs.dropdown', (e) => {
    const col = e.target && e.target.closest && e.target.closest('.kanban-list-col');
    if (col) col.classList.remove('has-dropdown-open');
  });

  app.addEventListener('submit', async (e) => {
    if (e.target.id === 'kanbanAddListForm') {
      e.preventDefault();
      const title = (document.getElementById('kanbanListName') || {}).value;
      const name = (title || '').trim();
      if (!name) return;
      await submitAddList(name);
      return;
    }
    const cardForm = e.target.closest('.kanban-add-card-form');
    if (cardForm && app.contains(cardForm)) {
      e.preventDefault();
      const title = (cardForm.querySelector('input[name="title"]') || {}).value;
      const name = (title || '').trim();
      if (!name) return;
      await submitAddCard(Number(cardForm.dataset.listId), name, cardForm);
      return;
    }
    const groupForm = e.target.closest('.kanban-add-group-form');
    if (groupForm && app.contains(groupForm)) {
      e.preventDefault();
      const listId = Number(groupForm.dataset.listId);
      const list = findList(listId);
      const input = groupForm.querySelector('input[name="title"]');
      const title = (input && input.value || '').trim();
      if (!list || !title) return;
      groupForm.remove();
      ignoreSSE = true;
      try {
        const data = await api(`/kanban/api/lists/${listId}/groups`, {
          method: 'POST',
          body: { title },
        });
        if (data.group) {
          list.groups = list.groups || [];
          list.groups.push(data.group);
          renderBoard();
        }
      } catch (err) {
        notify(err.message || 'Gruppe konnte nicht erstellt werden');
      } finally {
        ignoreSSE = false;
      }
    }
  });

  function startInlineGroupRename(groupId, titleEl) {
    let targetGroup = null;
    for (const l of board.lists || []) {
      const found = (l.groups || []).find((g) => g.id === groupId);
      if (found) {
        targetGroup = found;
        break;
      }
    }
    if (!targetGroup || !titleEl) return;

    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'form-control form-control-sm kanban-group-title-input';
    input.value = targetGroup.title || '';
    input.maxLength = 200;
    input.setAttribute('aria-label', i18n.groupName || 'Gruppenname');

    let finished = false;
    const restoreSpan = (newTitle) => {
      const span = document.createElement('span');
      span.className = 'kanban-card-group__title text-truncate is-editable';
      span.setAttribute('data-group-title', String(groupId));
      span.setAttribute('title', newTitle);
      span.textContent = newTitle;
      input.replaceWith(span);
    };

    const commit = async () => {
      if (finished) return;
      finished = true;
      const nextTitle = (input.value || '').trim();
      if (!nextTitle || nextTitle === (targetGroup.title || '')) {
        restoreSpan(targetGroup.title || '');
        return;
      }
      restoreSpan(nextTitle);
      ignoreSSE = true;
      try {
        const data = await api(`/kanban/api/groups/${groupId}`, { method: 'PATCH', body: { title: nextTitle } });
        if (data.group) {
          targetGroup.title = data.group.title;
          renderBoard();
        }
      } catch (err) {
        notify(err.message || 'Umbenennen fehlgeschlagen');
        renderBoard();
      } finally {
        ignoreSSE = false;
      }
    };

    input.addEventListener('keydown', (ke) => {
      if (ke.key === 'Enter') {
        ke.preventDefault();
        input.blur();
      } else if (ke.key === 'Escape') {
        ke.preventDefault();
        finished = true;
        restoreSpan(targetGroup.title || '');
      }
    });
    input.addEventListener('blur', commit);
    input.addEventListener('click', (ce) => ce.stopPropagation());

    titleEl.replaceWith(input);
    input.focus();
    input.select();
  }

  async function openCard(cardId, preloadedCard) {
    currentCardId = cardId;
    let card = preloadedCard || null;
    if (!card) {
      try {
        card = await api(`/kanban/api/cards/${cardId}`);
      } catch (err) {
        notify(err.message || 'Karte konnte nicht geladen werden');
        return;
      }
    }
    currentCardDetail = card;
    const tplBanner = document.getElementById('cardTemplateBanner');
    if (tplBanner) tplBanner.hidden = !card.is_template;
    const tplLabel = document.getElementById('cardToggleTemplateLabel');
    if (tplLabel) {
      tplLabel.textContent = card.is_template
        ? (i18n.cardTemplateUnmark || 'Vorlage aufheben')
        : (i18n.cardTemplateMark || 'Als Vorlage markieren');
    }
    const titleEl = document.getElementById('cardModalTitle');
    const descEl = document.getElementById('cardModalDescription');
    const listHidden = document.getElementById('cardModalListSelect');
    const listBtn = document.getElementById('cardModalListBtn');
    const listMenu = document.getElementById('cardModalListMenu');
    const coverEl = document.getElementById('cardModalCover');
    titleEl.value = card.title || '';
    if (descEl) descEl.value = card.description || '';
    renderCardDescriptionView(card);
    exitDescriptionEdit();
    cfEditMode = false;
    const currentList = findList(card.list_id);
    if (listHidden) listHidden.value = String(card.list_id || '');
    if (listBtn) {
      listBtn.textContent = (currentList && currentList.title) || card.list_title || '—';
      listBtn.disabled = shareScope !== 'board';
    }
    if (listMenu) {
      listMenu.innerHTML = (board.lists || []).map((l) =>
        `<li><button type="button" class="dropdown-item${l.id === card.list_id ? ' active' : ''}" data-list-id="${l.id}">${esc(l.title)}</button></li>`
      ).join('');
      listMenu.querySelectorAll('[data-list-id]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          if (!canEdit || !currentCardId) return;
          const listId = Number(btn.dataset.listId);
          if (!listId || listId === (currentCardDetail && currentCardDetail.list_id)) return;
          try {
            const r = await api(`/kanban/api/cards/${currentCardId}`, {
              method: 'PATCH',
              body: { list_id: listId },
            });
            if (r.card) {
              upsertCardLocal(r.card);
              renderBoard();
              openCard(currentCardId);
            }
          } catch (err) {
            notify(err.message || 'Verschieben fehlgeschlagen');
          }
        });
      });
    }
    coverEl.innerHTML = card.cover && card.cover.is_image
      ? `<img src="${esc(card.cover.preview_url || card.cover.url)}" alt="" loading="lazy" decoding="async">`
      : '';
    applyCoverAmbientColor(coverEl);
    updateCompleteBtn(!!card.completed);
    renderPollSection(card);
    document.getElementById('cardClearCoverBtn')?.toggleAttribute('disabled', !card.cover);
    const linkForm = document.getElementById('cardAttachLinkForm');
    if (linkForm) linkForm.hidden = true;

    const meta = document.getElementById('cardMetaRow');
    meta.innerHTML = `
      <div><strong>${esc(i18n.members || 'Mitglieder')}</strong><div class="d-flex gap-1 mt-1 flex-wrap">${
        (card.assignees || []).map((a) => avatarHtml(a)).join('') || '<span class="small text-muted">—</span>'
      }</div></div>
      <div><strong>Labels</strong><div class="d-flex gap-1 mt-1 flex-wrap">${
        (card.labels || []).map((lb) => labelChipHtml(lb, true)).join('') || '<span class="small text-muted">—</span>'
      }</div></div>
      ${card.due_date ? `<div><strong>Datum</strong><div>${esc(formatDueDisplay(card.due_date))}</div></div>` : ''}
    `;
    renderCardCustomFields(card);

    const clRoot = document.getElementById('cardChecklists');
    destroyChecklistItemSortables();
    clRoot.innerHTML = (card.checklists || []).map((cl) => {
      const done = (cl.items || []).filter((it) => it.done).length;
      const total = (cl.items || []).length;
      const pct = total ? Math.round((done / total) * 100) : 0;
      const fState = checklistFilterState.get(cl.id) || { hideDone: false, hidePending: false };
      return `
      <div class="kanban-checklist" data-checklist-id="${cl.id}">
        <div class="kanban-checklist-head">
          <input class="form-control form-control-sm kanban-checklist-title" data-checklist-id="${cl.id}" value="${esc(cl.title)}" data-orig-title="${esc(cl.title)}" maxlength="200" ${canEdit ? '' : 'readonly'}>
          <div class="dropdown">
            <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-bs-toggle="dropdown" data-bs-popper-config='{"strategy":"fixed"}' aria-expanded="false" aria-label="${esc(i18n.more || 'Optionen')}">
              <i class="bi bi-three-dots"></i>
            </button>
            <ul class="dropdown-menu dropdown-menu-end shadow-sm">
              <li>
                <button type="button" class="dropdown-item d-flex align-items-center justify-content-between gap-2" data-cl-toggle-done="${cl.id}">
                  <span><i class="bi bi-check2-square me-2"></i>${esc(i18n.hideDoneItems || 'Erledigte Elemente ausblenden')}</span>
                  <i class="bi bi-check2${fState.hideDone ? '' : ' invisible'}" data-cl-check-done="${cl.id}"></i>
                </button>
              </li>
              <li>
                <button type="button" class="dropdown-item d-flex align-items-center justify-content-between gap-2" data-cl-toggle-pending="${cl.id}">
                  <span><i class="bi bi-square me-2"></i>${esc(i18n.hidePendingItems || 'Unerledigte Elemente ausblenden')}</span>
                  <i class="bi bi-check2${fState.hidePending ? '' : ' invisible'}" data-cl-check-pending="${cl.id}"></i>
                </button>
              </li>
              ${canEdit ? `
              ${!isShare ? `
              <li><hr class="dropdown-divider"></li>
              <li>
                <button type="button" class="dropdown-item" data-cl-copy="${cl.id}">
                  <i class="bi bi-copy me-2"></i>${esc(i18n.copyChecklist || 'Checkliste kopieren…')}
                </button>
              </li>
              <li>
                <button type="button" class="dropdown-item" data-cl-move="${cl.id}">
                  <i class="bi bi-arrow-right-circle me-2"></i>${esc(i18n.moveChecklist || 'Checkliste verschieben…')}
                </button>
              </li>` : ''}
              <li><hr class="dropdown-divider"></li>
              <li>
                <button type="button" class="dropdown-item text-danger" data-del-checklist="${cl.id}">
                  <i class="bi bi-trash me-2"></i>${esc(i18n.delete || 'Löschen')}
                </button>
              </li>` : ''}
            </ul>
          </div>
        </div>
        <div class="kanban-checklist-progress">
          <span>${pct}%</span>
          <div class="kanban-checklist-progress__bar${pct === 100 ? ' is-complete' : ''}"><div style="width:${pct}%"></div></div>
        </div>
        <div class="kanban-checklist-items" data-checklist-items="${cl.id}">
        ${(cl.items || []).map((it) => {
          const isHiddenByFilter = (it.done && fState.hideDone) || (!it.done && fState.hidePending);
          const dueState = getChecklistDueState(it.due_date, it.done);
          const dueText = it.due_date ? formatChecklistDue(it.due_date) : '';
          const dueTitle = it.due_date ? formatDueDisplay(it.due_date) : (i18n.addDue || 'Fälligkeitsdatum hinzufügen');

          let dueHtml = '';
          if (it.due_date) {
            dueHtml = `
              <button type="button" class="kanban-checklist-item__due kanban-checklist-item__due--${dueState}" data-item-due="${it.id}" title="${esc(dueTitle)}" ${canEdit ? '' : 'disabled'}>
                <i class="bi bi-clock"></i>
                <span>${esc(dueText)}</span>
              </button>`;
          } else if (canEdit) {
            dueHtml = `
              <button type="button" class="kanban-checklist-item__icon-btn kanban-checklist-item__icon-btn--due" data-item-due="${it.id}" title="${esc(i18n.addDue || 'Fälligkeitsdatum hinzufügen')}">
                <i class="bi bi-clock"></i>
              </button>`;
          }

          const assignees = Array.isArray(it.assignees) && it.assignees.length
            ? it.assignees
            : (it.assignee ? [it.assignee] : []);
          let assigneeHtml = '';
          if (assignees.length) {
            const maxVisible = 3;
            const visibleAssignees = assignees.slice(0, maxVisible);
            const extraCount = assignees.length - visibleAssignees.length;
            const namesTitle = assignees.map((a) => a.name || '').filter(Boolean).join(', ');
            const avatarsMarkup = visibleAssignees.map((a) => {
              const aName = a.name || '';
              const aUrl = a.avatar_url || a.profile_picture;
              const aInitials = a.initials || '?';
              if (aUrl) {
                return `<span class="kanban-checklist-item__avatar"><img src="${esc(aUrl)}" alt="${esc(aName)}" data-initials="${esc(aInitials)}" onerror="var p=this.parentElement;if(p){p.classList.add('kanban-checklist-item__avatar--initials');p.innerHTML='<span></span>';p.querySelector('span').textContent=this.dataset.initials||'?';}"></span>`;
              }
              return `<span class="kanban-checklist-item__avatar kanban-checklist-item__avatar--initials"><span>${esc(aInitials)}</span></span>`;
            }).join('');
            const extraMarkup = extraCount > 0
              ? `<span class="kanban-checklist-item__avatar kanban-checklist-item__avatar--more">+${extraCount}</span>`
              : '';
            assigneeHtml = `
              <button type="button" class="kanban-checklist-item__assignees" data-item-assignee="${it.id}" title="${esc(namesTitle)}" ${canEdit ? '' : 'disabled'}>
                ${avatarsMarkup}${extraMarkup}
              </button>`;
          } else if (canEdit) {
            assigneeHtml = `
              <button type="button" class="kanban-checklist-item__icon-btn kanban-checklist-item__icon-btn--assign" data-item-assignee="${it.id}" title="${esc(i18n.assignMember || 'Person zuweisen')}">
                <i class="bi bi-person-plus"></i>
              </button>`;
          }

          return `
          <div class="kanban-checklist-item${it.done ? ' is-done' : ''}${isHiddenByFilter ? ' is-filtered-hidden' : ''}" data-item-id="${it.id}" data-item-done="${it.done ? '1' : '0'}">
            ${canEdit ? `<span class="kanban-checklist-item__drag" role="button" tabindex="0" aria-label="${esc(i18n.reorderItem || 'Zum Verschieben ziehen')}" title="${esc(i18n.reorderItem || 'Zum Verschieben ziehen')}"><i class="bi bi-grip-vertical" aria-hidden="true"></i></span>` : ''}
            <input type="checkbox" class="form-check-input kanban-checklist-item__check" data-item-id="${it.id}" ${it.done ? 'checked' : ''} ${canEdit ? '' : 'disabled'}>
            <div class="kanban-checklist-item__body">
              <span class="kanban-checklist-item__text${canEdit ? ' is-editable' : ''}" data-item-text="${it.id}">${esc(it.text)}</span>
            </div>
            <div class="kanban-checklist-item__meta">
              ${dueHtml}
              ${assigneeHtml}
              ${canEdit ? `
              <div class="dropdown kanban-checklist-item__dropdown">
                <button type="button" class="kanban-checklist-item__more-btn" data-bs-toggle="dropdown" data-bs-popper-config='{"strategy":"fixed"}' aria-expanded="false" title="${esc(i18n.more || 'Optionen')}">
                  <i class="bi bi-three-dots"></i>
                </button>
                <ul class="dropdown-menu dropdown-menu-end shadow-sm">
                  <li>
                    <button type="button" class="dropdown-item" data-item-due="${it.id}">
                      <i class="bi bi-clock me-2"></i>${it.due_date ? esc(i18n.changeDue || 'Fälligkeitsdatum ändern') : esc(i18n.addDue || 'Fälligkeitsdatum hinzufügen')}
                    </button>
                  </li>
                  <li>
                    <button type="button" class="dropdown-item" data-item-assignee="${it.id}">
                      <i class="bi bi-person${assignees.length ? '' : '-plus'} me-2"></i>${assignees.length ? esc(i18n.changeAssignee || 'Zuweisung ändern') : esc(i18n.assignMember || 'Person zuweisen')}
                    </button>
                  </li>
                  ${it.due_date ? `
                  <li>
                    <button type="button" class="dropdown-item" data-item-clear-due="${it.id}">
                      <i class="bi bi-calendar-x me-2"></i>${esc(i18n.clearDue || 'Fälligkeitsdatum entfernen')}
                    </button>
                  </li>` : ''}
                  ${assignees.length ? `
                  <li>
                    <button type="button" class="dropdown-item" data-item-clear-assignee="${it.id}">
                      <i class="bi bi-person-x me-2"></i>${esc(i18n.clearAssignee || 'Zuweisung entfernen')}
                    </button>
                  </li>` : ''}
                  <li><hr class="dropdown-divider"></li>
                  <li>
                    <button type="button" class="dropdown-item text-danger" data-item-del="${it.id}">
                      <i class="bi bi-trash me-2"></i>${esc(i18n.delete || 'Löschen')}
                    </button>
                  </li>
                </ul>
              </div>` : ''}
            </div>
          </div>`;
        }).join('')}
        </div>
        ${canEdit ? `<form class="kanban-add-item-form mt-2" data-checklist-id="${cl.id}">
          <input class="form-control form-control-sm kanban-pill-input" name="text" placeholder="Item…" autocomplete="off">
        </form>` : ''}
      </div>`;
    }).join('');

    clRoot.querySelectorAll('input[type=checkbox][data-item-id]').forEach((cb) => {
      cb.addEventListener('change', async () => {
        try {
          const r = await api(`/kanban/api/checklist-items/${cb.dataset.itemId}`, {
            method: 'PATCH', body: { done: cb.checked },
          });
          if (r.card) {
            upsertCardLocal(r.card);
            renderBoard();
            openCard(cardId);
          }
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    clRoot.querySelectorAll('[data-item-due]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        const itemId = Number(btn.getAttribute('data-item-due'));
        let item = null;
        (card.checklists || []).forEach((cl) => {
          (cl.items || []).forEach((it) => { if (it.id === itemId) item = it; });
        });
        checklistItemDueTarget = itemId;
        const input = document.getElementById('kanbanDueInput');
        if (input) input.value = toDatetimeLocalValue(item && item.due_date);
        getModal('kanbanDueModal')?.show();
      });
    });
    clRoot.querySelectorAll('[data-item-assignee]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        checklistItemAssigneeTarget = Number(btn.getAttribute('data-item-assignee'));
        renderMembersPicker({ checklistItemId: checklistItemAssigneeTarget, card });
        getModal('kanbanMembersModal')?.show();
      });
    });
    clRoot.querySelectorAll('[data-item-clear-due]').forEach((btn) => {
      btn.addEventListener('click', async (ev) => {
        ev.preventDefault();
        try {
          const itemId = btn.getAttribute('data-item-clear-due');
          const r = await api(`/kanban/api/checklist-items/${itemId}`, {
            method: 'PATCH',
            body: { due_date: null },
          });
          if (r.card) upsertCardLocal(r.card);
          renderBoard();
          openCard(cardId);
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    clRoot.querySelectorAll('[data-item-clear-assignee]').forEach((btn) => {
      btn.addEventListener('click', async (ev) => {
        ev.preventDefault();
        try {
          const itemId = btn.getAttribute('data-item-clear-assignee');
          const r = await api(`/kanban/api/checklist-items/${itemId}`, {
            method: 'PATCH',
            body: { assignee_ids: [] },
          });
          if (r.card) upsertCardLocal(r.card);
          renderBoard();
          openCard(cardId);
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    clRoot.querySelectorAll('[data-cl-copy]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        openTransferModal({ kind: 'checklist', action: 'copy', id: Number(btn.getAttribute('data-cl-copy')) });
      });
    });
    clRoot.querySelectorAll('[data-cl-move]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        openTransferModal({ kind: 'checklist', action: 'move', id: Number(btn.getAttribute('data-cl-move')) });
      });
    });
    clRoot.querySelectorAll('[data-item-del]').forEach((btn) => {
      btn.addEventListener('click', async (ev) => {
        ev.preventDefault();
        if (!(await askConfirm(i18n.delete || 'Löschen?'))) return;
        try {
          const r = await api(`/kanban/api/checklist-items/${btn.getAttribute('data-item-del')}`, { method: 'DELETE' });
          if (r && r.card) upsertCardLocal(r.card);
          renderBoard();
          openCard(cardId);
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    clRoot.querySelectorAll('.kanban-add-item-form').forEach((f) => {
      f.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const text = f.text.value.trim();
        if (!text) return;
        try {
          await api(`/kanban/api/checklists/${f.dataset.checklistId}/items`, {
            method: 'POST', body: { text },
          });
          openCard(cardId);
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    clRoot.querySelectorAll('.kanban-checklist-title').forEach((inp) => {
      inp.addEventListener('keydown', (ke) => {
        if (ke.key === 'Enter') {
          ke.preventDefault();
          inp.blur();
        } else if (ke.key === 'Escape') {
          ke.preventDefault();
          inp.value = inp.dataset.origTitle || '';
          inp.blur();
        }
      });
      inp.addEventListener('change', async () => {
        const title = inp.value.trim();
        if (!title) {
          inp.value = inp.dataset.origTitle || '';
          return;
        }
        try {
          const r = await api(`/kanban/api/checklists/${inp.dataset.checklistId}`, {
            method: 'PATCH', body: { title },
          });
          inp.dataset.origTitle = title;
          if (r.card) upsertCardLocal(r.card);
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });

    function applyChecklistFilter(clId) {
      const clEl = clRoot.querySelector(`.kanban-checklist[data-checklist-id="${clId}"]`);
      if (!clEl) return;
      const fState = checklistFilterState.get(clId) || { hideDone: false, hidePending: false };
      clEl.querySelectorAll('.kanban-checklist-item').forEach((row) => {
        const isDone = row.getAttribute('data-item-done') === '1';
        const hidden = (isDone && fState.hideDone) || (!isDone && fState.hidePending);
        row.classList.toggle('is-filtered-hidden', hidden);
      });
      const doneCheck = clEl.querySelector(`[data-cl-check-done="${clId}"]`);
      if (doneCheck) doneCheck.classList.toggle('invisible', !fState.hideDone);
      const pendingCheck = clEl.querySelector(`[data-cl-check-pending="${clId}"]`);
      if (pendingCheck) pendingCheck.classList.toggle('invisible', !fState.hidePending);
    }

    clRoot.querySelectorAll('[data-cl-toggle-done]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        const clId = Number(btn.getAttribute('data-cl-toggle-done'));
        const fState = checklistFilterState.get(clId) || { hideDone: false, hidePending: false };
        fState.hideDone = !fState.hideDone;
        checklistFilterState.set(clId, fState);
        applyChecklistFilter(clId);
      });
    });

    clRoot.querySelectorAll('[data-cl-toggle-pending]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        const clId = Number(btn.getAttribute('data-cl-toggle-pending'));
        const fState = checklistFilterState.get(clId) || { hideDone: false, hidePending: false };
        fState.hidePending = !fState.hidePending;
        checklistFilterState.set(clId, fState);
        applyChecklistFilter(clId);
      });
    });

    if (canEdit) {
      function attachChecklistItemEdit(span) {
        span.addEventListener('click', () => {
          const row = span.closest('.kanban-checklist-item');
          const itemId = Number(span.getAttribute('data-item-text'));
          if (!row || !itemId || row.classList.contains('is-editing')) return;
          const origText = span.textContent || '';
          const input = document.createElement('input');
          input.type = 'text';
          input.className = 'kanban-checklist-item__input';
          input.value = origText;
          input.maxLength = 500;
          row.classList.add('is-editing');
          span.replaceWith(input);
          input.focus();
          input.select();

          let doneEdit = false;
          const restore = (txt) => {
            row.classList.remove('is-editing');
            const nextSpan = document.createElement('span');
            nextSpan.className = 'kanban-checklist-item__text is-editable';
            nextSpan.setAttribute('data-item-text', String(itemId));
            nextSpan.textContent = txt;
            input.replaceWith(nextSpan);
            attachChecklistItemEdit(nextSpan);
          };

          const commitItem = async () => {
            if (doneEdit) return;
            doneEdit = true;
            const nextText = (input.value || '').trim();
            if (!nextText || nextText === origText) {
              restore(origText);
              return;
            }
            try {
              const r = await api(`/kanban/api/checklist-items/${itemId}`, {
                method: 'PATCH',
                body: { text: nextText },
              });
              if (r.card) {
                upsertCardLocal(r.card);
                renderBoard();
                openCard(cardId);
              } else {
                restore(nextText);
              }
            } catch (err) {
              notify(err.message || 'Fehler');
              restore(origText);
            }
          };

          input.addEventListener('keydown', (ke) => {
            if (ke.key === 'Enter') {
              ke.preventDefault();
              input.blur();
            } else if (ke.key === 'Escape') {
              ke.preventDefault();
              doneEdit = true;
              restore(origText);
            }
          });
          input.addEventListener('blur', commitItem);
        });
      }
      clRoot.querySelectorAll('.kanban-checklist-item__text.is-editable').forEach(attachChecklistItemEdit);

      if (window.Sortable) {
        const updateChecklistProgressUI = (updatedCard) => {
          (updatedCard.checklists || []).forEach((cl) => {
            const clEl = clRoot.querySelector(`.kanban-checklist[data-checklist-id="${cl.id}"]`);
            if (!clEl) return;
            const done = (cl.items || []).filter((it) => it.done).length;
            const total = (cl.items || []).length;
            const pct = total ? Math.round((done / total) * 100) : 0;
            const pctLabel = clEl.querySelector('.kanban-checklist-progress > span');
            if (pctLabel) pctLabel.textContent = `${pct}%`;
            const bar = clEl.querySelector('.kanban-checklist-progress__bar');
            if (bar) {
              bar.classList.toggle('is-complete', pct === 100);
              const fill = bar.querySelector('div');
              if (fill) fill.style.width = `${pct}%`;
            }
            applyChecklistFilter(cl.id);
          });
        };

        clRoot.querySelectorAll('.kanban-checklist-items').forEach((itemsContainer) => {
          const inst = Sortable.create(itemsContainer, {
            group: `kanban-checklist-items-${card.id}`,
            animation: 180,
            handle: '.kanban-checklist-item__drag',
            draggable: '.kanban-checklist-item',
            filter: '.is-editing',
            preventOnFilter: false,
            forceFallback: true,
            ghostClass: 'kanban-checklist-item--ghost',
            chosenClass: 'kanban-checklist-item--chosen',
            dragClass: 'kanban-checklist-item--drag',
            touchStartThreshold: 4,
            scrollSensitivity: 48,
            scrollSpeed: 12,
            onStart: () => {
              clRoot.classList.add('is-dragging-item');
            },
            onEnd: async (evt) => {
              clRoot.classList.remove('is-dragging-item');
              if (evt.from === evt.to && evt.oldIndex === evt.newIndex) return;
              const targetClId = Number(evt.to.dataset.checklistItems);
              if (!targetClId) return;
              const order = Array.from(evt.to.querySelectorAll('.kanban-checklist-item'))
                .map((el) => Number(el.dataset.itemId))
                .filter((id) => Number.isFinite(id) && id > 0);
              ignoreSSE = true;
              try {
                const r = await api(`/kanban/api/checklists/${targetClId}/items/reorder`, {
                  method: 'POST',
                  body: { order },
                });
                if (r && r.card) {
                  upsertCardLocal(r.card);
                  if (evt.from !== evt.to) {
                    updateChecklistProgressUI(r.card);
                    renderBoard();
                  }
                }
              } catch (err) {
                notify(err.message || i18n.moveFailed || 'Verschieben fehlgeschlagen');
                await openCard(cardId);
              } finally {
                ignoreSSE = false;
              }
            },
          });
          checklistItemSortables.push(inst);
        });
      }
    }
    clRoot.querySelectorAll('[data-del-checklist]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (!(await askConfirm(i18n.delete || 'Löschen?'))) return;
        try {
          await api(`/kanban/api/checklists/${btn.getAttribute('data-del-checklist')}`, { method: 'DELETE' });
          openCard(cardId);
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });

    const attRoot = document.getElementById('cardAttachments');
    const atts = card.attachments || [];
    const coverId = card.cover_attachment_id || (card.cover && card.cover.id) || null;
    const links = atts.filter((a) => a.is_link);
    const files = atts.filter((a) => !a.is_link);

    function formatAddedAt(iso) {
      if (!iso) return '';
      return `${formatDueDisplay(iso)} ${esc(i18n.addedSuffix || 'hinzugefügt')}`;
    }

    function getFaviconUrl(rawUrl) {
      if (!rawUrl) return null;
      try {
        const target = rawUrl.startsWith('http://') || rawUrl.startsWith('https://') ? rawUrl : `https://${rawUrl}`;
        const u = new URL(target);
        const host = (u.hostname || '').toLowerCase().replace(/\.$/, '');
        if (!host || host === 'localhost' || host === '127.0.0.1' || host.endsWith('.local')) return null;
        return `https://www.google.com/s2/favicons?domain=${encodeURIComponent(host)}&sz=64`;
      } catch (_) {
        return null;
      }
    }

    const lightboxItems = (atts || [])
      .filter((a) => a && a.portal_file_access !== false && (
        (a.is_image && (a.preview_url || a.url)) ||
        (!a.is_link && a.is_pdf && a.preview_url)
      ))
      .map((a) => ({
        id: a.id,
        attachmentId: a.id,
        kind: (!a.is_link && a.is_pdf) ? 'pdf' : 'image',
        src: a.preview_url || a.url,
        title: a.filename || '',
        meta: a.created_at ? formatAddedAt(a.created_at) : '',
        openUrl: a.is_link ? a.url : (a.preview_url || a.url),
        downloadUrl: a.url || a.preview_url,
      }));
    const lightboxIndexById = new Map();
    lightboxItems.forEach((item, idx) => {
      if (item.id != null) lightboxIndexById.set(Number(item.id), idx);
    });

    function attachThumb(a) {
      if (a.is_portal_folder) {
        return `<div class="kanban-attach-thumb kanban-attach-thumb--icon"><i class="bi bi-folder-fill text-warning"></i></div>`;
      }
      if (a.is_portal_file) {
        if (a.is_image && a.preview_url) {
          const lbIdx = lightboxIndexById.get(Number(a.id));
          return `<img class="kanban-attach-thumb" src="${esc(a.preview_url)}" alt=""${lbIdx != null ? ` data-lightbox-index="${lbIdx}"` : ''}>`;
        }
        return `<div class="kanban-attach-thumb kanban-attach-thumb--icon"><i class="bi bi-file-earmark-text"></i></div>`;
      }
      if (a.is_link) {
        if (a.is_image && a.preview_url) {
          const lbIdx = lightboxIndexById.get(Number(a.id));
          return `<img class="kanban-attach-thumb" src="${esc(a.preview_url)}" alt=""${lbIdx != null ? ` data-lightbox-index="${lbIdx}"` : ''}>`;
        }
        if (a.is_portal_link) {
          const iconClass = a.portal_icon || 'bi-link-45deg';
          return `<div class="kanban-attach-thumb kanban-attach-thumb--icon"><i class="bi ${esc(iconClass)}"></i></div>`;
        }
        const fav = a.favicon_url || getFaviconUrl(a.external_url || a.url);
        if (fav) {
          return `<div class="kanban-attach-thumb kanban-attach-thumb--icon kanban-attach-thumb--favicon">
            <img class="kanban-attach-favicon" src="${esc(fav)}" alt="" loading="lazy" onerror="this.onerror=null;this.parentElement.innerHTML='<i class=\\\'bi bi-link-45deg\\\'></i>';">
          </div>`;
        }
        return `<div class="kanban-attach-thumb kanban-attach-thumb--icon"><i class="bi bi-link-45deg"></i></div>`;
      }
      if (a.is_image && a.preview_url) {
        const lbIdx = lightboxIndexById.get(Number(a.id));
        return `<img class="kanban-attach-thumb" src="${esc(a.preview_url)}" alt=""${lbIdx != null ? ` data-lightbox-index="${lbIdx}"` : ''}>`;
      }
      if (a.is_pdf) {
        const lbIdx = lightboxIndexById.get(Number(a.id));
        return `<div class="kanban-attach-thumb kanban-attach-thumb--badge"${lbIdx != null ? ` data-lightbox-index="${lbIdx}"` : ''}>PDF</div>`;
      }
      const ext = ((a.filename || '').split('.').pop() || '').toUpperCase().slice(0, 4);
      return `<div class="kanban-attach-thumb kanban-attach-thumb--badge">${esc(ext || 'FILE')}</div>`;
    }

    function attachRow(a) {
      const useEuroOffice = Boolean(!a.is_link && a.onlyoffice_enabled && a.onlyoffice_url);
      const viewUrl = useEuroOffice ? a.onlyoffice_url : (a.is_link ? a.url : (a.preview_url || a.url));
      const downloadUrl = a.url || a.preview_url;
      const isCover = coverId && Number(coverId) === Number(a.id);
      const rawUrl = a.external_url || (a.is_link ? a.url : null);
      const showPortalSub = Boolean(a.is_link && a.is_portal_link && a.portal_subtitle);
      const showSubUrl = !showPortalSub && a.is_link && !a.is_portal_file && rawUrl && rawUrl !== a.filename;
      const accessBlocked = a.google_access === false || a.portal_file_access === false || a.portal_link_access === false;
      const openDisabled = a.portal_file_access === false || a.portal_link_access === false;
      const isPortalAttachmentLink = Boolean(
        a.is_portal_link ||
        a.is_portal_file ||
        a.is_portal_folder ||
        (a.is_link && isPortalHref(viewUrl))
      );
      const openTarget = (useEuroOffice || isPortalAttachmentLink) ? '_self' : '_blank';
      const targetAttrs = openTarget === '_self' ? ' target="_self"' : ' target="_blank" rel="noopener"';
      const lbIdx = lightboxIndexById.get(Number(a.id));
      const lbAttr = lbIdx != null ? ` data-lightbox-index="${lbIdx}"` : '';
      const useLightboxForAction = lbIdx != null && !useEuroOffice;
      return `<div class="kanban-attach-row${isCover ? ' is-cover' : ''}" data-att-id="${a.id}">
        ${attachThumb(a)}
        <div class="kanban-attach-row__info">
          ${openDisabled
            ? `<span class="kanban-attach-row__name text-warning"><i class="bi bi-lock-fill me-1"></i>${esc(a.filename)}</span>`
            : `<a class="kanban-attach-row__name${accessBlocked ? ' text-warning' : ''}" href="${esc(safeUrl(viewUrl))}"${lbIdx != null ? lbAttr : targetAttrs}>${accessBlocked ? '<i class="bi bi-lock-fill me-1"></i>' : ''}${esc(a.filename)}</a>`}
          ${showPortalSub ? `<div class="kanban-attach-row__url" title="${esc(rawUrl || '')}">${esc(a.portal_subtitle)}</div>` : ''}
          ${showSubUrl ? `<div class="kanban-attach-row__url" title="${esc(rawUrl)}">${esc(rawUrl)}</div>` : ''}
          <div class="kanban-attach-row__meta">
            ${a.created_at ? `<span>${formatAddedAt(a.created_at)}</span>` : ''}
            ${isCover ? `<span class="kanban-attach-cover-mark" title="${esc(i18n.setCover || 'Titelbild')}"><i class="bi bi-image-fill"></i> ${esc(i18n.setCover || 'Titelbild')}</span>` : ''}
          </div>
        </div>
        <div class="kanban-attach-row__actions">
          ${openDisabled ? '' : `<a class="btn btn-sm mod-pill-btn mod-pill-btn--icon" href="${esc(safeUrl(viewUrl))}"${useLightboxForAction ? lbAttr : targetAttrs} title="${esc(useEuroOffice ? (i18n.editEuroOffice || 'In Euro-Office bearbeiten') : (i18n.view || 'Ansehen'))}"><i class="bi ${useEuroOffice ? 'bi-pencil-square' : (useLightboxForAction ? 'bi-arrows-fullscreen' : 'bi-box-arrow-up-right')}"></i></a>`}
          ${!openDisabled && useEuroOffice && downloadUrl ? `<a class="btn btn-sm mod-pill-btn mod-pill-btn--icon" href="${esc(safeUrl(downloadUrl))}" target="_blank" rel="noopener" title="${esc(i18n.download || 'Herunterladen')}"><i class="bi bi-download"></i></a>` : ''}
          ${!openDisabled && !accessBlocked && !a.is_portal_folder ? `<button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--icon" data-share-att="${a.id}" title="${esc(i18n.shareFile || 'Datei teilen')}"><i class="bi bi-share"></i></button>` : ''}
          ${canEdit && a.is_image && !isCover ? `<button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--icon" data-set-cover="${a.id}" title="${esc(i18n.setCover || 'Titelbild')}"><i class="bi bi-image"></i></button>` : ''}
          ${canEdit && isCover ? `<button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--icon" data-clear-cover="1" title="${esc(i18n.removeCover || 'Titelbild entfernen')}"><i class="bi bi-image-fill text-warning"></i></button>` : ''}
          ${canEdit ? `<button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--icon mod-pill-btn--ghost" data-del-att="${a.id}" title="${esc(i18n.delete || 'Löschen')}"><i class="bi bi-trash"></i></button>` : ''}
        </div>
      </div>`;
    }

    let html = '';
    if (links.length) {
      html += `<div class="kanban-attach-section"><div class="kanban-attach-section__title">${esc(i18n.links || 'Links')}</div>
        <div class="kanban-attach-section__list">${links.map(attachRow).join('')}</div></div>`;
    }
    if (files.length) {
      html += `<div class="kanban-attach-section"><div class="kanban-attach-section__title">${esc(i18n.files || 'Dateien')}</div>
        <div class="kanban-attach-section__list">${files.map(attachRow).join('')}</div></div>`;
    }
    attRoot.innerHTML = html || '<p class="text-muted small">Keine Anhänge</p>';

    attRoot.querySelectorAll('[data-lightbox-index]').forEach((el) => {
      el.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const idx = Number(el.getAttribute('data-lightbox-index'));
        if (Number.isFinite(idx) && lightboxItems[idx]) {
          openImageLightbox(lightboxItems, idx);
        }
      });
    });

    attRoot.querySelectorAll('[data-set-cover]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          const r = await api(`/kanban/api/cards/${cardId}`, {
            method: 'PATCH',
            body: { cover_attachment_id: Number(btn.getAttribute('data-set-cover')) },
          });
          if (r.card) {
            upsertCardLocal(r.card);
            openCard(cardId);
            renderBoard();
          }
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    attRoot.querySelectorAll('[data-clear-cover]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          const r = await api(`/kanban/api/cards/${cardId}`, {
            method: 'PATCH',
            body: { cover_attachment_id: null },
          });
          if (r.card) {
            upsertCardLocal(r.card);
            openCard(cardId);
            renderBoard();
          }
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
    attRoot.querySelectorAll('[data-del-att]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (!(await askConfirm(i18n.deleteAttachmentConfirm || 'Anhang löschen?'))) return;
        try {
          await api(`/kanban/api/attachments/${btn.getAttribute('data-del-att')}`, { method: 'DELETE' });
          openCard(cardId);
          refreshBoard();
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });

    attRoot.querySelectorAll('[data-share-att]').forEach((btn) => {
      const getAtt = () => {
        const attId = Number(btn.getAttribute('data-share-att'));
        return (atts || []).find((x) => Number(x.id) === attId);
      };
      btn.addEventListener('pointerenter', () => {
        const att = getAtt();
        if (att) prepareShareFile(att);
      });
      btn.addEventListener('focus', () => {
        const att = getAtt();
        if (att) prepareShareFile(att);
      });
      btn.addEventListener('click', () => {
        const att = getAtt();
        if (att) shareAttachmentDirectly(att);
      });
    });

    const commentsRoot = document.getElementById('kanbanCardComments');
    if (commentsRoot) {
      if (isShare) {
        commentsRoot.hidden = true;
      } else {
        commentsRoot.hidden = false;
        const oldForm = commentsRoot.querySelector('.comment-form');
        if (oldForm) {
          const clone = oldForm.cloneNode(true);
          const ta = clone.querySelector('.comment-textarea');
          if (ta) ta.value = '';
          oldForm.replaceWith(clone);
        }
        const commentsList = commentsRoot.querySelector('.comments-list');
        if (commentsList) {
          commentsList.innerHTML = '';
          commentsList.classList.add('is-empty');
        }
        if (window.CommentSystem) {
          commentSystem = new window.CommentSystem('kanban_card', cardId, 'kanbanCardComments');
          window.commentSystem = commentSystem;
        }
      }
    }

    ensureCardModal()?.show();

    if (shareScope === 'board') {
      try {
        const act = await api(`/kanban/api/boards/${boardId}/activity?card_id=${cardId}`);
        if (currentCardId === cardId) {
          const actRoot = document.getElementById('kanbanCardActivity');
          if (actRoot) {
            actRoot.innerHTML = (act.activities || []).map((a) => `
              <div class="kanban-activity-item">
                <div class="kanban-activity-item__avatar">${avatarHtml(a.user || { name: '?', initials: '?' })}</div>
                <div class="kanban-activity-item__body">
                  <div class="kanban-activity-item__text">
                    <strong>${esc((a.user && a.user.name) || '?')}</strong>
                    <span class="kanban-activity-item__action">${esc(a.action_label || a.action || '')}</span>
                  </div>
                  ${a.detail ? `<div class="kanban-activity-detail">${esc(a.detail)}</div>` : ''}
                  <div class="kanban-activity-item__meta">${esc(a.created_at_display || formatDueDisplay(a.created_at) || '')}</div>
                </div>
              </div>`).join('') || '<p class="text-muted small">—</p>';
          }
        }
      } catch (_) {
        if (currentCardId === cardId) {
          const actRoot = document.getElementById('kanbanCardActivity');
          if (actRoot) actRoot.innerHTML = '';
        }
      }
    } else {
      const actRoot = document.getElementById('kanbanCardActivity');
      if (actRoot) actRoot.innerHTML = '';
    }
  }

  function renderPollSection(card) {
    currentCardDetail = card;
    const section = document.getElementById('cardPollSection');
    const countEl = document.getElementById('cardVoteCount');
    const pollCount = document.getElementById('cardPollVoteCount');
    const pollText = document.getElementById('cardPollText');
    const pollVoteLabel = document.getElementById('cardPollVoteLabel');
    const topVoteBtn = document.getElementById('cardVoteBtn');
    const votes = card.vote_count || 0;
    if (countEl) countEl.textContent = votes;
    if (pollCount) pollCount.textContent = votes;
    if (pollVoteLabel) pollVoteLabel.textContent = card.voted_by_me ? (i18n.voteWithdraw || 'Zurücknehmen') : (i18n.voteAgree || 'Zustimmen');
    if (topVoteBtn) {
      topVoteBtn.classList.toggle('is-active', !!card.voted_by_me);
      topVoteBtn.title = card.poll_text
        ? (card.voted_by_me ? 'Stimme zurücknehmen' : 'Zustimmen')
        : (canEdit ? 'Abstimmung erstellen' : 'Keine Abstimmung');
    }
    if (!section) return;
    if (card.poll_text) {
      section.hidden = false;
      if (pollText) pollText.textContent = card.poll_text;
    } else {
      section.hidden = true;
      if (pollText) pollText.textContent = '';
    }
  }

  async function savePollText(text) {
    if (!currentCardId) return;
    const r = await api(`/kanban/api/cards/${currentCardId}`, {
      method: 'PATCH',
      body: { poll_text: text },
    });
    if (r.card) {
      upsertCardLocal(r.card);
      renderPollSection(r.card);
      renderBoard();
    }
  }

  async function toggleVote() {
    if (!currentCardId) return;
    const currentUid = document.getElementById('current-user-id')?.dataset.userId;
    if (!currentUid) return;
    const r = await api(`/kanban/api/cards/${currentCardId}/vote`, { method: 'POST', body: {} });
    if (r.card) {
      upsertCardLocal(r.card);
      renderPollSection(r.card);
      renderBoard();
    }
  }

  document.getElementById('cardVoteBtn')?.addEventListener('click', async () => {
    if (!currentCardId) return;
    try {
      const hasPoll = !!(currentCardDetail && currentCardDetail.poll_text);
      if (!hasPoll) {
        if (!canEdit) {
          notify('Keine Abstimmung vorhanden');
          return;
        }
        document.getElementById('kanbanPollInput').value = '';
        getModal('kanbanPollModal')?.show();
        return;
      }
      await toggleVote();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('cardPollVoteBtn')?.addEventListener('click', async () => {
    try {
      await toggleVote();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('cardPollEditBtn')?.addEventListener('click', () => {
    const text = document.getElementById('cardPollText')?.textContent || '';
    document.getElementById('kanbanPollInput').value = text;
    getModal('kanbanPollModal')?.show();
  });

  document.getElementById('cardPollClearBtn')?.addEventListener('click', async () => {
    if (!(await askConfirm(i18n.deletePollConfirm || 'Abstimmung entfernen?'))) return;
    try {
      await savePollText('');
      getModal('kanbanPollModal')?.hide();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('kanbanPollSave')?.addEventListener('click', async () => {
    const text = (document.getElementById('kanbanPollInput')?.value || '').trim();
    if (!text) {
      notify('Bitte Text eingeben');
      return;
    }
    try {
      await savePollText(text);
      getModal('kanbanPollModal')?.hide();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  function updateCompleteBtn(completed) {
    const btn = document.getElementById('cardCompleteBtn');
    if (!btn) return;
    btn.classList.toggle('is-completed', !!completed);
    btn.setAttribute('aria-pressed', completed ? 'true' : 'false');
    btn.innerHTML = completed
      ? '<i class="bi bi-check-circle-fill" aria-hidden="true"></i>'
      : '<i class="bi bi-circle" aria-hidden="true"></i>';
  }

  document.getElementById('cardCompleteBtn')?.addEventListener('click', async () => {
    if (!canEdit || !currentCardId) return;
    const next = !(currentCardDetail && currentCardDetail.completed);
    try {
      const r = await api(`/kanban/api/cards/${currentCardId}`, {
        method: 'PATCH',
        body: { completed: next },
      });
      if (r.card) {
        upsertCardLocal(r.card);
        updateCompleteBtn(!!r.card.completed);
        renderBoard();
      }
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('cardClearCoverBtn')?.addEventListener('click', async () => {
    if (!currentCardId) return;
    try {
      const r = await api(`/kanban/api/cards/${currentCardId}`, {
        method: 'PATCH',
        body: { cover_attachment_id: null },
      });
      if (r.card) {
        upsertCardLocal(r.card);
        openCard(currentCardId);
        renderBoard();
      }
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('cardAttachLinkBtn')?.addEventListener('click', () => {
    const form = document.getElementById('cardAttachLinkForm');
    if (!form) return;
    form.hidden = false;
    document.getElementById('cardAttachLinkUrl')?.focus();
  });

  document.getElementById('cardAttachLinkCancel')?.addEventListener('click', () => {
    const form = document.getElementById('cardAttachLinkForm');
    if (form) form.hidden = true;
  });

  let linkTitleFetchTimer = null;
  const linkUrlInput = document.getElementById('cardAttachLinkUrl');
  const linkTitleInput = document.getElementById('cardAttachLinkTitle');

  linkUrlInput?.addEventListener('input', () => {
    const rawVal = (linkUrlInput.value || '').trim();
    if (!rawVal || (linkTitleInput && linkTitleInput.value.trim())) return;
    clearTimeout(linkTitleFetchTimer);
    linkTitleFetchTimer = setTimeout(async () => {
      if (linkTitleInput && !linkTitleInput.value.trim() && (rawVal.startsWith('http://') || rawVal.startsWith('https://') || rawVal.startsWith('/') || rawVal.includes('.'))) {
        try {
          linkTitleInput.setAttribute('placeholder', 'Titel wird ermittelt…');
          const res = await api(`/kanban/api/fetch-url-title?url=${encodeURIComponent(rawVal)}`);
          if (res && res.title && !linkTitleInput.value.trim()) {
            linkTitleInput.value = res.title;
          }
        } catch (_) {
        } finally {
          linkTitleInput.setAttribute('placeholder', 'Titel (optional / automatisch)');
        }
      }
    }, 400);
  });

  document.getElementById('cardAttachLinkForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!currentCardId) return;
    const url = (document.getElementById('cardAttachLinkUrl')?.value || '').trim();
    const title = (document.getElementById('cardAttachLinkTitle')?.value || '').trim();
    if (!url) return;
    try {
      await api(`/kanban/api/cards/${currentCardId}/attachments`, {
        method: 'POST',
        body: { url, title },
      });
      e.target.hidden = true;
      document.getElementById('cardAttachLinkUrl').value = '';
      document.getElementById('cardAttachLinkTitle').value = '';
      openCard(currentCardId);
      refreshBoard();
    } catch (err) {
      notify(err.message || 'Link konnte nicht hinzugefügt werden');
    }
  });

  async function uploadCardFiles(files, { asCover } = {}) {
    const fileList = Array.from(files || []).filter(Boolean);
    if (!fileList.length || !currentCardId) return;
    const fd = new FormData();
    fileList.forEach((file) => fd.append('files', file));
    const headers = { 'X-Requested-With': 'XMLHttpRequest' };
    if (shareToken) headers['X-Share-Token'] = shareToken;
    const res = await fetch(`/kanban/api/cards/${currentCardId}/attachments`, {
      method: 'POST',
      headers,
      body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Upload fehlgeschlagen');
    if (asCover && data.attachment && data.attachment.id) {
      await api(`/kanban/api/cards/${currentCardId}`, {
        method: 'PATCH',
        body: { cover_attachment_id: data.attachment.id },
      });
    }
    openCard(currentCardId);
    refreshBoard();
  }

  document.getElementById('cardCoverFile')?.addEventListener('change', async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!file) return;
    try {
      await uploadCardFiles([file], { asCover: true });
    } catch (err) {
      notify(err.message || 'Upload fehlgeschlagen');
    }
  });

  document.getElementById('cardAttachFile')?.addEventListener('change', async (e) => {
    const files = e.target.files ? Array.from(e.target.files) : [];
    e.target.value = '';
    if (!files.length) return;
    try {
      await uploadCardFiles(files, { asCover: false });
    } catch (err) {
      notify(err.message || 'Upload fehlgeschlagen');
    }
  });

  document.getElementById('cardDeleteBtn')?.addEventListener('click', async () => {
    resetCardMoreMenu();
    if (!currentCardId || !(await askConfirm(i18n.deleteCardConfirm || 'Karte löschen?'))) return;
    try {
      await api(`/kanban/api/cards/${currentCardId}`, { method: 'DELETE' });
      ensureCardModal()?.hide();
      for (const l of board.lists) {
        l.cards = (l.cards || []).filter((c) => c.id !== currentCardId);
      }
      currentCardId = null;
      renderBoard();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('cardModalTitle')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      e.target.blur();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.target.value = (currentCardDetail && currentCardDetail.title) || '';
      e.target.blur();
    }
  });
  document.getElementById('cardModalTitle')?.addEventListener('change', async (e) => {
    if (!canEdit || !currentCardId) return;
    try {
      const r = await api(`/kanban/api/cards/${currentCardId}`, { method: 'PATCH', body: { title: e.target.value } });
      if (r.card) {
        if (currentCardDetail) currentCardDetail.title = r.card.title;
        upsertCardLocal(r.card);
        renderBoard();
      }
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });
  function syncCardDescriptionCollapse() {
    const viewEl = document.getElementById('cardModalDescriptionView');
    const toggleBtn = document.getElementById('cardDescToggleMore');
    const toggleLabel = document.getElementById('cardDescToggleMoreLabel');
    if (!viewEl || !toggleBtn || viewEl.hidden) return;
    if (viewEl.classList.contains('is-expanded')) {
      toggleBtn.hidden = false;
      return;
    }
    if (viewEl.offsetParent === null && viewEl.clientHeight === 0 && viewEl.scrollHeight === 0) return;
    if (viewEl.scrollHeight > 270) {
      viewEl.classList.add('is-collapsed');
      toggleBtn.hidden = false;
      if (toggleLabel) toggleLabel.textContent = toggleBtn.dataset.showMore || 'Mehr anzeigen';
      const icon = toggleBtn.querySelector('i');
      if (icon) icon.className = 'bi bi-chevron-down me-1';
    } else {
      viewEl.classList.remove('is-collapsed');
      toggleBtn.hidden = true;
    }
  }
  const descViewElForObserver = document.getElementById('cardModalDescriptionView');
  if (descViewElForObserver && typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(() => {
      syncCardDescriptionCollapse();
    }).observe(descViewElForObserver);
  }
  function renderCardDescriptionView(card) {
    const viewEl = document.getElementById('cardModalDescriptionView');
    const placeholderEl = document.getElementById('cardDescPlaceholder');
    const editBtn = document.getElementById('cardDescEditBtn');
    const toggleBtn = document.getElementById('cardDescToggleMore');
    if (!viewEl) return;

    const raw = (card && card.description) || '';
    const html = (card && card.description_html) || '';
    const hasContent = raw.trim().length > 0;

    if (editBtn) editBtn.hidden = !canEdit || !hasContent;

    if (!hasContent) {
      viewEl.innerHTML = '';
      viewEl.hidden = true;
      viewEl.classList.remove('is-collapsed', 'is-expanded', 'is-editable');
      if (toggleBtn) toggleBtn.hidden = true;
      if (placeholderEl) placeholderEl.hidden = !canEdit;
      return;
    }

    if (placeholderEl) placeholderEl.hidden = true;
    viewEl.hidden = false;
    viewEl.classList.remove('is-collapsed', 'is-expanded');
    viewEl.classList.toggle('is-editable', !!canEdit);
    if (html) {
      viewEl.innerHTML = html;
    } else {
      viewEl.textContent = raw;
    }
    viewEl.querySelectorAll('a[href]').forEach((a) => {
      if (isPortalHref(a.getAttribute('href'))) {
        a.removeAttribute('target');
        a.removeAttribute('rel');
      } else {
        a.setAttribute('target', '_blank');
        a.setAttribute('rel', 'noopener noreferrer');
      }
    });

    if (toggleBtn) {
      toggleBtn.hidden = true;
      requestAnimationFrame(syncCardDescriptionCollapse);
    }
  }

  function enterDescriptionEdit() {
    if (!canEdit) return;
    const viewWrap = document.getElementById('cardDescViewWrap');
    const editorWrap = document.getElementById('cardDescEditor');
    const editBtn = document.getElementById('cardDescEditBtn');
    const descEl = document.getElementById('cardModalDescription');
    if (!editorWrap || !descEl) return;

    descEl.value = (currentCardDetail && currentCardDetail.description) || '';
    if (viewWrap) viewWrap.hidden = true;
    if (editBtn) editBtn.hidden = true;
    editorWrap.hidden = false;
    if (window.MarkdownToolbar) {
      window.MarkdownToolbar.init({
        editorId: 'cardModalDescription',
        i18n: window.MARKDOWN_EDITOR_I18N || {},
      });
    }
    descEl.focus();
  }

  function exitDescriptionEdit() {
    const viewWrap = document.getElementById('cardDescViewWrap');
    const editorWrap = document.getElementById('cardDescEditor');
    const editBtn = document.getElementById('cardDescEditBtn');
    if (editorWrap) editorWrap.hidden = true;
    if (viewWrap) viewWrap.hidden = false;
    const hasContent = !!((currentCardDetail && currentCardDetail.description) || '').trim();
    if (editBtn) editBtn.hidden = !canEdit || !hasContent;
  }

  async function saveDescription() {
    if (!canEdit || !currentCardId) return;
    const descEl = document.getElementById('cardModalDescription');
    const saveBtn = document.getElementById('cardDescSaveBtn');
    if (!descEl) return;
    const val = descEl.value;
    if (saveBtn) saveBtn.disabled = true;
    try {
      const r = await api(`/kanban/api/cards/${currentCardId}`, {
        method: 'PATCH',
        body: { description: val },
      });
      if (r.card) {
        currentCardDetail = r.card;
        upsertCardLocal(r.card);
        renderCardDescriptionView(r.card);
      }
      exitDescriptionEdit();
    } catch (err) {
      notify(err.message || 'Fehler');
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  }

  document.getElementById('cardDescEditBtn')?.addEventListener('click', enterDescriptionEdit);
  document.getElementById('cardDescPlaceholder')?.addEventListener('click', enterDescriptionEdit);
  document.getElementById('cardModalDescriptionView')?.addEventListener('click', (e) => {
    if (!canEdit) return;
    if (e.target.closest('a[href]')) return;
    const sel = window.getSelection();
    if (sel && sel.toString().length > 0) return;
    enterDescriptionEdit();
  });
  document.getElementById('cardDescCancelBtn')?.addEventListener('click', exitDescriptionEdit);
  document.getElementById('cardDescSaveBtn')?.addEventListener('click', saveDescription);
  document.getElementById('cardDescToggleMore')?.addEventListener('click', () => {
    const viewEl = document.getElementById('cardModalDescriptionView');
    const toggleBtn = document.getElementById('cardDescToggleMore');
    const toggleLabel = document.getElementById('cardDescToggleMoreLabel');
    if (!viewEl || !toggleBtn) return;
    const collapsed = viewEl.classList.contains('is-collapsed');
    viewEl.classList.toggle('is-collapsed', !collapsed);
    viewEl.classList.toggle('is-expanded', collapsed);
    if (toggleLabel) {
      toggleLabel.textContent = collapsed
        ? (toggleBtn.dataset.showLess || 'Weniger anzeigen')
        : (toggleBtn.dataset.showMore || 'Mehr anzeigen');
    }
    const icon = toggleBtn.querySelector('i');
    if (icon) icon.className = collapsed ? 'bi bi-chevron-up me-1' : 'bi bi-chevron-down me-1';
  });
  document.getElementById('cardModalDescription')?.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      saveDescription();
    }
  });
  document.querySelectorAll('#cardDescEditor .kanban-md-btn[data-md-action]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (window.MarkdownToolbar) {
        window.MarkdownToolbar.formatText(btn.dataset.mdAction);
      }
    });
  });

  document.getElementById('cardAddChecklist')?.addEventListener('click', () => {
    if (!currentCardId) return;
    showNewChecklistForm();
  });

  document.getElementById('cardAddDue')?.addEventListener('click', () => {
    if (!currentCardId) return;
    checklistItemDueTarget = null;
    const input = document.getElementById('kanbanDueInput');
    if (input) input.value = toDatetimeLocalValue(currentCardDetail && currentCardDetail.due_date);
    getModal('kanbanDueModal')?.show();
  });

  const dueModalEl = document.getElementById('kanbanDueModal');
  let dueModalInitialValue = '';
  let dueModalHandled = false;

  async function saveDueDate(val, { closeModal = true } = {}) {
    if (!currentCardId) return;
    const cardId = currentCardId;
    const itemId = checklistItemDueTarget;
    checklistItemDueTarget = null;
    try {
      if (itemId) {
        await api(`/kanban/api/checklist-items/${itemId}`, {
          method: 'PATCH',
          body: { due_date: val || null },
        });
      } else {
        await api(`/kanban/api/cards/${cardId}`, {
          method: 'PATCH',
          body: { due_date: val || null },
        });
      }
      if (closeModal) getModal('kanbanDueModal')?.hide();
      if (currentCardId === cardId) openCard(cardId);
      refreshBoard();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  }

  const dueWheelRoot = document.getElementById('kanbanDueWheelRoot');
  const dueWheelPicker = dueWheelRoot
    ? createWheelDateTimePicker(dueWheelRoot, {
        showFooter: false,
        onChange: (val) => {
          const inp = document.getElementById('kanbanDueInput');
          if (inp) inp.value = val;
        },
      })
    : null;

  if (dueModalEl) {
    dueModalEl.addEventListener('show.bs.modal', () => {
      dueModalHandled = false;
      const inp = document.getElementById('kanbanDueInput');
      dueModalInitialValue = inp?.value || '';
      if (dueWheelPicker) {
        const hasNonZeroTime = /T\d{2}:\d{2}/.test(dueModalInitialValue) && !dueModalInitialValue.endsWith('T00:00');
        dueWheelPicker.setValue(dueModalInitialValue, { hasTimeHint: hasNonZeroTime });
        if (inp && !dueModalInitialValue) {
          dueModalInitialValue = dueWheelPicker.getValue();
          inp.value = dueModalInitialValue;
        }
      }
    });
    dueModalEl.addEventListener('shown.bs.modal', () => {
      dueWheelPicker?.snapNow();
    });
    dueModalEl.addEventListener('hide.bs.modal', () => {
      if (dueModalEl.contains(document.activeElement)) {
        try { document.activeElement.blur(); } catch (_) {}
      }
      if (!dueModalHandled && currentCardId) {
        const val = document.getElementById('kanbanDueInput')?.value || '';
        if (val !== dueModalInitialValue) {
          dueModalHandled = true;
          saveDueDate(val || null, { closeModal: false });
        }
      }
    });
    dueModalEl.addEventListener('hidden.bs.modal', () => {
      if (!dueModalHandled) checklistItemDueTarget = null;
    });
  }

  document.getElementById('kanbanDueForm')?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!currentCardId) return;
    dueModalHandled = true;
    const val = document.getElementById('kanbanDueInput')?.value || '';
    await saveDueDate(val || null, { closeModal: true });
  });

  (function initPortalFileAttachPicker() {
    const toggleBtn = document.getElementById('cardAttachPortalFileBtn');
    const searchInput = document.getElementById('cardPortalFileSearch');
    const navEl = document.getElementById('cardPortalFileNav');
    const backBtn = document.getElementById('cardPortalFileBackBtn');
    const breadcrumbsEl = document.getElementById('cardPortalFileBreadcrumbs');
    const progressEl = document.getElementById('cardPortalFileProgress');
    const listEl = document.getElementById('cardPortalFileList');
    if (!toggleBtn || !listEl) return;

    let searchTimer = null;
    let activeController = null;
    let requestSeq = 0;
    let currentFolderId = null;

    function setLoading(isLoading) {
      if (progressEl) {
        progressEl.hidden = !isLoading;
      }
    }

    function renderNavigation(res) {
      if (!navEl || !breadcrumbsEl || !backBtn) return;
      const isSearch = Boolean(res && res.is_search);
      const currentFolder = res && res.current_folder;
      if (isSearch || !currentFolder) {
        navEl.hidden = true;
        breadcrumbsEl.innerHTML = '';
        return;
      }
      navEl.hidden = false;
      const parentId = res.parent_folder_id;
      backBtn.setAttribute('data-portal-nav-folder', parentId ? String(parentId) : '');
      const crumbs = Array.isArray(res.breadcrumbs) ? res.breadcrumbs : [];
      const rootLabel = esc(i18n.portalFileRoot || 'Alle Dateien');
      const parts = [
        `<button type="button" class="kanban-portal-crumb-btn" data-portal-nav-folder="">${rootLabel}</button>`,
      ];
      crumbs.forEach((crumb, idx) => {
        parts.push('<i class="bi bi-chevron-right kanban-portal-crumb-sep" aria-hidden="true"></i>');
        if (idx === crumbs.length - 1) {
          parts.push(`<span class="kanban-portal-crumb-current text-truncate">${esc(crumb.name)}</span>`);
        } else {
          parts.push(`<button type="button" class="kanban-portal-crumb-btn text-truncate" data-portal-nav-folder="${crumb.id}">${esc(crumb.name)}</button>`);
        }
      });
      breadcrumbsEl.innerHTML = parts.join('');
    }

    async function loadPortalFiles(q, folderId) {
      if (activeController) {
        try { activeController.abort(); } catch (_) {}
      }
      const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
      activeController = controller;
      const seq = ++requestSeq;
      setLoading(true);
      listEl.innerHTML = `<div class="small text-muted px-2 py-2">${esc(i18n.loading || 'Laden...')}</div>`;
      try {
        const params = new URLSearchParams();
        params.set('q', q || '');
        if (!q && folderId) {
          params.set('folder_id', String(folderId));
        }
        const res = await api(
          `/kanban/api/portal-files?${params.toString()}`,
          controller ? { signal: controller.signal } : undefined
        );
        if (seq !== requestSeq) return;
        renderNavigation(res);
        const folders = (res && res.folders) || [];
        const files = (res && res.files) || [];
        if (!folders.length && !files.length) {
          listEl.innerHTML = `<div class="small text-muted px-2 py-2">${esc(i18n.portalFileEmpty || 'Keine Dateien gefunden')}</div>`;
          return;
        }
        const openLabel = esc(i18n.portalFileOpen || 'Öffnen');
        const attachLabel = esc(i18n.portalFileAttach || 'Anhängen');
        const folderHtml = folders.map((fld) => `
          <div class="kanban-portal-folder-row d-flex align-items-center justify-content-between gap-2">
            <button type="button"
                    class="kanban-portal-folder-open-trigger"
                    data-portal-folder-open="${fld.id}"
                    title="${esc(fld.name)}">
              <i class="bi bi-folder-fill text-warning flex-shrink-0"></i>
              <span class="text-truncate fw-medium">${esc(fld.name)}</span>
              ${fld.parent_name ? `<small class="text-muted flex-shrink-0 text-truncate kanban-portal-item-meta">${esc(fld.parent_name)}</small>` : ''}
            </button>
            <div class="d-flex align-items-center gap-1 flex-shrink-0">
              <button type="button"
                      class="btn btn-sm mod-pill-btn mod-pill-btn--outline kanban-portal-action-btn"
                      data-portal-folder-open="${fld.id}"
                      title="${openLabel}">
                <i class="bi bi-folder2-open"></i>
                <span>${openLabel}</span>
              </button>
              <button type="button"
                      class="btn btn-sm mod-pill-btn mod-pill-btn--accent kanban-portal-action-btn"
                      data-portal-folder-attach="${fld.id}"
                      title="${attachLabel}">
                <i class="bi bi-paperclip"></i>
                <span>${attachLabel}</span>
              </button>
            </div>
          </div>`).join('');
        const fileHtml = files.map((f) => `
          <button type="button"
                  class="dropdown-item rounded d-flex align-items-center justify-content-between gap-2 text-truncate kanban-portal-file-row"
                  data-portal-file-id="${f.id}">
            <span class="text-truncate d-flex align-items-center gap-2 min-w-0">
              <i class="bi bi-file-earmark-text flex-shrink-0"></i>
              <span class="text-truncate">${esc(f.name)}</span>
            </span>
            <span class="d-flex align-items-center gap-2 flex-shrink-0">
              ${f.folder_name ? `<small class="text-muted text-truncate kanban-portal-item-meta">${esc(f.folder_name)}</small>` : ''}
              <i class="bi bi-paperclip text-muted" aria-hidden="true"></i>
            </span>
          </button>`).join('');
        listEl.innerHTML = folderHtml + fileHtml;
      } catch (err) {
        if (err && err.name === 'AbortError') return;
        if (seq !== requestSeq) return;
        listEl.innerHTML = `<div class="small text-danger px-2 py-2">${esc((err && err.message) || 'Fehler')}</div>`;
      } finally {
        if (seq === requestSeq) {
          setLoading(false);
        }
        if (activeController === controller) {
          activeController = null;
        }
      }
    }

    toggleBtn.addEventListener('show.bs.dropdown', () => {
      clearTimeout(searchTimer);
      currentFolderId = null;
      if (searchInput) searchInput.value = '';
      if (navEl) navEl.hidden = true;
      loadPortalFiles('', null);
    });

    toggleBtn.addEventListener('shown.bs.dropdown', () => {
      if (searchInput) {
        setTimeout(() => searchInput.focus(), 0);
      }
    });

    searchInput?.addEventListener('input', () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        const q = searchInput.value.trim();
        loadPortalFiles(q, q ? null : currentFolderId);
      }, 180);
    });

    searchInput?.addEventListener('search', () => {
      clearTimeout(searchTimer);
      const q = searchInput.value.trim();
      loadPortalFiles(q, q ? null : currentFolderId);
    });

    navEl?.addEventListener('click', (ev) => {
      const navBtn = ev.target.closest('[data-portal-nav-folder]');
      if (!navBtn) return;
      ev.preventDefault();
      ev.stopPropagation();
      const rawId = navBtn.getAttribute('data-portal-nav-folder');
      currentFolderId = rawId ? Number(rawId) : null;
      if (searchInput) searchInput.value = '';
      loadPortalFiles('', currentFolderId);
    });

    listEl.addEventListener('click', async (ev) => {
      const openBtn = ev.target.closest('[data-portal-folder-open]');
      if (openBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        const nextFolderId = Number(openBtn.getAttribute('data-portal-folder-open'));
        if (!nextFolderId) return;
        currentFolderId = nextFolderId;
        if (searchInput) searchInput.value = '';
        loadPortalFiles('', currentFolderId);
        return;
      }

      const folderAttachBtn = ev.target.closest('[data-portal-folder-attach]');
      const fileBtn = ev.target.closest('[data-portal-file-id]');
      const btn = folderAttachBtn || fileBtn;
      if (!btn || !currentCardId) return;
      const body = folderAttachBtn
        ? { portal_folder_id: Number(folderAttachBtn.getAttribute('data-portal-folder-attach')) }
        : { portal_file_id: Number(fileBtn.getAttribute('data-portal-file-id')) };
      if (!(body.portal_folder_id || body.portal_file_id)) return;
      btn.disabled = true;
      setLoading(true);
      try {
        await api(`/kanban/api/cards/${currentCardId}/attachments`, {
          method: 'POST',
          body,
        });
        if (window.bootstrap && bootstrap.Dropdown) {
          bootstrap.Dropdown.getOrCreateInstance(toggleBtn).hide();
        }
        openCard(currentCardId);
        refreshBoard();
      } catch (err) {
        notify(err.message || 'Fehler');
        btn.disabled = false;
      } finally {
        setLoading(false);
      }
    });
  })();

  document.getElementById('kanbanDueClear')?.addEventListener('click', async () => {
    if (!currentCardId) return;
    dueModalHandled = true;
    await saveDueDate(null, { closeModal: true });
  });

  function renderMembersPicker(opts) {
    const options = opts || {};
    const list = document.getElementById('kanbanMembersList');
    if (!list) return;
    const itemId = options.checklistItemId || checklistItemAssigneeTarget;
    let assigned = new Set();
    if (itemId) {
      const card = options.card || currentCardDetail;
      (card && card.checklists || []).forEach((cl) => {
        (cl.items || []).forEach((it) => {
          if (it.id !== itemId) return;
          (it.assignee_ids || []).forEach((uid) => assigned.add(uid));
          (it.assignees || []).forEach((a) => { if (a && a.id) assigned.add(a.id); });
          if (it.assignee_id) assigned.add(it.assignee_id);
          if (it.assignee && it.assignee.id) assigned.add(it.assignee.id);
        });
      });
    } else {
      assigned = new Set((currentCardDetail && currentCardDetail.assignees || []).map((a) => a.id));
    }
    const members = board.members || [];
    list.innerHTML = members.map((m) =>
      `<button type="button" class="kanban-label-pick-btn${assigned.has(m.id) ? ' is-on' : ''}" data-user-id="${m.id}">
        ${avatarHtml(m)}
        <span>${esc(m.name || '')}</span>
      </button>`
    ).join('') || '<p class="text-muted small">Keine Mitglieder</p>';
    list.querySelectorAll('[data-user-id]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const userId = Number(btn.dataset.userId);
        try {
          if (itemId) {
            const r = await api(`/kanban/api/checklist-items/${itemId}`, {
              method: 'PATCH',
              body: { toggle_assignee_id: userId },
            });
            if (r.card) {
              upsertCardLocal(r.card);
              currentCardDetail = r.card;
              renderBoard();
              renderMembersPicker({ checklistItemId: itemId, card: r.card });
              openCard(currentCardId, r.card);
            }
          } else {
            const r = await api(`/kanban/api/cards/${currentCardId}/assignees`, {
              method: 'POST',
              body: { user_id: userId },
            });
            if (r.card) {
              upsertCardLocal(r.card);
              currentCardDetail = { ...(currentCardDetail || {}), assignees: r.card.assignees || [] };
              const metaAssignees = document.querySelector('#cardMetaRow > div');
              if (metaAssignees) {
                metaAssignees.innerHTML = `<strong>${esc(i18n.members || 'Mitglieder')}</strong><div class="d-flex gap-1 mt-1 flex-wrap">${
                  (currentCardDetail.assignees || []).map((a) => avatarHtml(a)).join('') || '<span class="small text-muted">—</span>'
                }</div>`;
              }
              renderBoard();
              renderMembersPicker();
            }
          }
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
  }

  document.getElementById('cardAddMembers')?.addEventListener('click', () => {
    checklistItemAssigneeTarget = null;
    renderMembersPicker();
    getModal('kanbanMembersModal')?.show();
  });

  function renderLabelPicker() {
    const list = document.getElementById('kanbanLabelList');
    if (!list) return;
    const attached = new Set((currentCardDetail && currentCardDetail.labels || []).map((l) => l.id));
    list.innerHTML = (board.labels || []).map((lb) =>
      `<button type="button" class="kanban-label-pick-btn${attached.has(lb.id) ? ' is-on' : ''}" data-label-id="${lb.id}">
        <span class="kanban-label-swatch" style="background:${esc(lb.color)}"></span>
        <span>${esc(lb.name)}</span>
      </button>`
    ).join('') || '<p class="text-muted small mb-0">Keine Labels</p>';
    list.querySelectorAll('[data-label-id]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          const r = await api(`/kanban/api/cards/${currentCardId}/labels`, {
            method: 'POST',
            body: { label_id: Number(btn.dataset.labelId) },
          });
          if (r.card) upsertCardLocal(r.card);
          openCard(currentCardId);
          refreshBoard();
          renderLabelPicker();
        } catch (err) {
          notify(err.message || 'Fehler');
        }
      });
    });
  }

  document.getElementById('cardAddLabel')?.addEventListener('click', () => {
    renderLabelPicker();
    getModal('kanbanLabelModal')?.show();
  });

  document.getElementById('kanbanCreateLabelForm')?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const form = ev.target;
    const name = (form.name.value || '').trim();
    const color = form.color.value || '#ef4444';
    try {
      const r = await api(`/kanban/api/boards/${boardId}/labels`, {
        method: 'POST',
        body: { name, color },
      });
      if (r.label) {
        board.labels = board.labels || [];
        board.labels.push(r.label);
      }
      form.reset();
      form.color.value = '#ef4444';
      if (currentCardId && r.label) {
        await api(`/kanban/api/cards/${currentCardId}/labels`, {
          method: 'POST',
          body: { label_id: r.label.id },
        });
        openCard(currentCardId);
        refreshBoard();
      }
      renderLabelPicker();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  let shareScopeOptions = [];
  let selectedShareScopeLabel = i18n.shareScopeBoard || 'Gesamtes Board';

  function buildShareScopeOptions() {
    const opts = [{
      value: 'board',
      label: i18n.shareScopeBoard || 'Gesamtes Board',
      icon: 'bi-kanban',
      search: (i18n.shareScopeBoard || 'Gesamtes Board').toLowerCase(),
    }];
    (board.lists || []).forEach((lst) => {
      if (lst.archived) return;
      const label = `${i18n.shareScopeList || 'Liste'}: ${lst.title}`;
      opts.push({
        value: `list:${lst.id}`,
        label,
        icon: 'bi-list-ul',
        search: label.toLowerCase(),
      });
    });
    (board.lists || []).forEach((lst) => {
      if (lst.archived) return;
      (lst.cards || []).forEach((c) => {
        if (c.archived) return;
        const label = `${i18n.shareScopeCard || 'Karte'}: ${c.title} (${lst.title})`;
        opts.push({
          value: `card:${c.id}`,
          label,
          icon: 'bi-card-text',
          search: label.toLowerCase(),
        });
      });
    });
    shareScopeOptions = opts;
    return opts;
  }

  function setShareScopeSelection(value) {
    const hidden = document.getElementById('kanbanShareScope');
    const searchInput = document.getElementById('kanbanShareScopeSearch');
    const opts = shareScopeOptions.length ? shareScopeOptions : buildShareScopeOptions();
    const match = opts.find((o) => o.value === value) || opts[0];
    selectedShareScopeLabel = match ? match.label : (i18n.shareScopeBoard || 'Gesamtes Board');
    if (hidden) hidden.value = match ? match.value : 'board';
    if (searchInput) searchInput.value = selectedShareScopeLabel;
  }

  function renderShareScopeMenu(filterQuery) {
    const menu = document.getElementById('kanbanShareScopeMenu');
    const hidden = document.getElementById('kanbanShareScope');
    if (!menu) return;
    const opts = shareScopeOptions.length ? shareScopeOptions : buildShareScopeOptions();
    const q = (filterQuery || '').trim().toLowerCase();
    const currentVal = (hidden && hidden.value) || 'board';
    const filtered = q ? opts.filter((o) => o.search.includes(q)) : opts;
    if (!filtered.length) {
      menu.innerHTML = `<div class="px-3 py-2 small text-muted">${esc(i18n.shareScopeNoResults || 'Keine Treffer')}</div>`;
      return;
    }
    menu.innerHTML = filtered.map((o) => {
      const isAct = o.value === currentVal;
      return `<button type="button" class="dropdown-item d-flex align-items-center gap-2${isAct ? ' active' : ''}" data-share-scope-opt="${esc(o.value)}">
        <i class="bi ${esc(o.icon)} flex-shrink-0" aria-hidden="true"></i>
        <span class="text-truncate">${esc(o.label)}</span>
      </button>`;
    }).join('');
    menu.querySelectorAll('[data-share-scope-opt]').forEach((btn) => {
      btn.addEventListener('mousedown', (ev) => {
        ev.preventDefault();
        const val = btn.getAttribute('data-share-scope-opt');
        setShareScopeSelection(val);
        closeShareScopeMenu();
      });
    });
  }

  function openShareScopeMenu(filterQuery) {
    const menu = document.getElementById('kanbanShareScopeMenu');
    const searchInput = document.getElementById('kanbanShareScopeSearch');
    if (!menu) return;
    buildShareScopeOptions();
    renderShareScopeMenu(filterQuery);
    menu.classList.add('show');
    if (searchInput) searchInput.setAttribute('aria-expanded', 'true');
  }

  function closeShareScopeMenu(restoreLabel = true) {
    const menu = document.getElementById('kanbanShareScopeMenu');
    const searchInput = document.getElementById('kanbanShareScopeSearch');
    if (menu) menu.classList.remove('show');
    if (searchInput) {
      searchInput.setAttribute('aria-expanded', 'false');
      if (restoreLabel) searchInput.value = selectedShareScopeLabel;
    }
  }

  (function initShareScopeSearch() {
    const searchInput = document.getElementById('kanbanShareScopeSearch');
    const picker = document.getElementById('kanbanShareScopePicker');
    if (!searchInput || !picker) return;
    searchInput.addEventListener('focus', () => {
      openShareScopeMenu('');
      try { searchInput.select(); } catch (_) {}
    });
    searchInput.addEventListener('click', () => {
      openShareScopeMenu('');
    });
    searchInput.addEventListener('input', () => {
      openShareScopeMenu(searchInput.value);
    });
    searchInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        closeShareScopeMenu(true);
        searchInput.blur();
        return;
      }
      if (ev.key === 'Enter') {
        const menu = document.getElementById('kanbanShareScopeMenu');
        if (menu && menu.classList.contains('show')) {
          ev.preventDefault();
          const first = menu.querySelector('[data-share-scope-opt]');
          if (first) {
            setShareScopeSelection(first.getAttribute('data-share-scope-opt'));
            closeShareScopeMenu(true);
          }
        }
      }
    });
    document.addEventListener('click', (ev) => {
      if (!picker.contains(ev.target)) {
        closeShareScopeMenu(true);
      }
    });
  })();

  function populateShareScopeSelect(selectedValue) {
    buildShareScopeOptions();
    const hidden = document.getElementById('kanbanShareScope');
    const targetVal = selectedValue || (hidden && hidden.value) || 'board';
    setShareScopeSelection(targetVal);
    closeShareScopeMenu(true);
  }

  async function openShareModal(initialTab = 'users', opts = {}) {
    const modalEl = document.getElementById('kanbanShareModal');
    if (!modalEl) return;

    const shareList = document.getElementById('kanbanShareList');
    const portalList = document.getElementById('kanbanPortalUsersList');
    if (shareList) shareList.innerHTML = '<tr><td colspan="6" class="text-muted small">Lade Freigabelinks…</td></tr>';
    if (portalList) portalList.innerHTML = '<tr><td colspan="4" class="text-muted small">Lade Portalsnutzer…</td></tr>';

    const targetScopeVal = (opts && opts.scope && opts.scope !== 'board' && opts.scopeId)
      ? `${opts.scope}:${opts.scopeId}`
      : 'board';
    populateShareScopeSelect(targetScopeVal);

    if (initialTab === 'links') {
      const linksTabBtn = document.getElementById('kanbanShareTabLinksBtn');
      if (linksTabBtn) {
        try {
          if (window.bootstrap && bootstrap.Tab) {
            bootstrap.Tab.getOrCreateInstance(linksTabBtn).show();
          } else {
            linksTabBtn.click();
          }
        } catch (_) {
          linksTabBtn.click();
        }
      }
    } else {
      const usersTabBtn = document.getElementById('kanbanShareTabUsersBtn');
      if (usersTabBtn) {
        try {
          if (window.bootstrap && bootstrap.Tab) {
            bootstrap.Tab.getOrCreateInstance(usersTabBtn).show();
          } else {
            usersTabBtn.click();
          }
        } catch (_) {
          usersTabBtn.click();
        }
      }
    }

    try {
      getModal(modalEl)?.show();
    } catch (_) {}

    loadPortalUsersShare();
    loadPublicShares();
  }

  document.getElementById('kanbanShareModal')?.addEventListener('show.bs.modal', () => {
    populateShareScopeSelect();
    loadPortalUsersShare();
    loadPublicShares();
  });

  document.getElementById('cardShareBtn')?.addEventListener('click', () => {
    if (!canManage || !currentCardId) return;
    const targetCardId = currentCardId;
    getModal('kanbanCardModal')?.hide();
    setTimeout(() => {
      openShareModal('links', { scope: 'card', scopeId: targetCardId });
    }, 150);
  });

  async function loadPortalUsersShare() {
    const portalList = document.getElementById('kanbanPortalUsersList');
    const userSelect = document.getElementById('kanbanAddUserSelect');
    try {
      const membersData = await api(`/kanban/api/boards/${boardId}/members`);
      if (membersData && membersData.members) {
        board.members = membersData.members;
        renderPortalUsersRows(membersData.members, !!membersData.can_transfer_ownership);
      }
    } catch (err) {
      if (portalList) {
        portalList.innerHTML = `<tr><td colspan="4" class="text-danger small">${esc(err.message || 'Fehler beim Laden der Portalsnutzer')}</td></tr>`;
      }
    }

    if (canManage && userSelect) {
      try {
        const candidatesData = await api(`/kanban/api/boards/${boardId}/candidate_users`);
        if (candidatesData && candidatesData.users) {
          const nonMembers = candidatesData.users.filter((u) => !u.is_member);
          userSelect.innerHTML = '<option value="">Benutzer auswählen…</option>' +
            nonMembers.map((u) => `<option value="${u.id}">${esc(u.name || u.email)} (${esc(u.email || '')})</option>`).join('');
        }
      } catch (err) {
        userSelect.innerHTML = `<option value="">${esc(err.message || 'Fehler beim Laden der Benutzer')}</option>`;
      }
    }
  }

  function renderPortalUsersRows(members, canTransfer) {
    const list = document.getElementById('kanbanPortalUsersList');
    if (!list) return;
    if (!members || !members.length) {
      list.innerHTML = '<tr><td colspan="4" class="text-muted small">Keine Portalsnutzer gefunden.</td></tr>';
      return;
    }

    list.innerHTML = members.map((m) => {
      const roleLabel = m.is_owner || m.role === 'owner' ? 'Inhaber'
        : (m.role === 'admin' ? 'Administrator' : 'Mitglied');
      const roleBadgeClass = m.is_owner || m.role === 'owner' ? 'kanban-role-badge--owner'
        : (m.role === 'admin' ? 'kanban-role-badge--admin' : 'kanban-role-badge--member');
      const accessNote = m.is_creator ? 'Board-Ersteller'
        : (m.is_explicit ? 'Direkt freigegeben'
        : (board.visibility === 'team' ? `Team (${esc(board.team_name || 'Team')})` : 'Portalweit'));

      return `
        <tr data-member-id="${m.id}">
          <td>
            <div class="d-flex align-items-center gap-2">
              ${avatarHtml(m)}
              <div>
                <div class="fw-semibold">${esc(m.name || 'Benutzer')}</div>
                <div class="small text-muted">${esc(m.email || '')}</div>
              </div>
            </div>
          </td>
          <td>
            ${canManage && !m.is_owner ? `
              <select class="form-select form-select-sm kanban-pill-input" data-change-role="${m.id}" data-mod-pill-select style="width: auto; min-width: 8.5rem;">
                <option value="member" ${m.role === 'member' ? 'selected' : ''}>Mitglied</option>
                <option value="admin" ${m.role === 'admin' ? 'selected' : ''}>Administrator</option>
              </select>
            ` : `<span class="kanban-role-badge ${roleBadgeClass}">${esc(roleLabel)}</span>`}
          </td>
          <td>
            <small class="text-muted">${accessNote}</small>
          </td>
          <td class="text-end text-nowrap">
            ${canTransfer && !m.is_owner ? `
              <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-transfer-owner="${m.id}" data-member-name="${esc(m.name || 'Benutzer')}" title="${esc(i18n.transferOwnership || 'Eigentumsrechte übertragen')}">
                <i class="bi bi-key"></i>
              </button>
            ` : ''}
            ${canManage && !m.is_owner && m.is_explicit ? `
              <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost text-danger" data-del-member="${m.id}" data-member-name="${esc(m.name || 'Benutzer')}" title="Freigabe entfernen">
                <i class="bi bi-trash"></i>
              </button>
            ` : ''}
          </td>
        </tr>
      `;
    }).join('');

    window.InventoryPillSelect?.enhanceMarked(list);
    list.querySelectorAll('[data-transfer-owner]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const userId = Number(btn.getAttribute('data-transfer-owner'));
        const name = btn.getAttribute('data-member-name') || 'Benutzer';
        const msg = (i18n.transferOwnershipConfirm || 'Eigentumsrechte dieses Boards wirklich an "{name}" übertragen?').replace('{name}', name);
        if (!(await askConfirm(msg, {
          danger: false,
          title: i18n.transferOwnership || 'Eigentumsrechte übertragen',
        }))) return;
        try {
          const r = await api(`/kanban/api/boards/${boardId}/transfer-ownership`, {
            method: 'POST',
            body: { user_id: userId },
          });
          if (r && r.created_by) board.created_by = r.created_by;
          notify(i18n.transferOwnershipDone || 'Eigentumsrechte übertragen.');
          loadPortalUsersShare();
        } catch (err) {
          notify(err.message || 'Übertragung fehlgeschlagen');
        }
      });
    });

    list.querySelectorAll('[data-change-role]').forEach((sel) => {
      sel.addEventListener('change', async () => {
        const userId = Number(sel.getAttribute('data-change-role'));
        const newRole = sel.value;
        try {
          await api(`/kanban/api/boards/${boardId}/members`, {
            method: 'POST',
            body: { user_id: userId, role: newRole },
          });
          notify('Rolle aktualisiert');
          loadPortalUsersShare();
        } catch (err) {
          notify(err.message || 'Änderung fehlgeschlagen');
          loadPortalUsersShare();
        }
      });
    });

    list.querySelectorAll('[data-del-member]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const userId = btn.getAttribute('data-del-member');
        const name = btn.getAttribute('data-member-name') || 'Benutzer';
        const msg = (i18n.removeShareUserConfirm || 'Freigabe für "{name}" auf diesem Board entfernen?').replace('{name}', name);
        if (!(await askConfirm(msg))) return;
        try {
          await api(`/kanban/api/boards/${boardId}/members/${userId}`, { method: 'DELETE' });
          notify('Freigabe entfernt');
          loadPortalUsersShare();
        } catch (err) {
          notify(err.message || 'Entfernen fehlgeschlagen');
        }
      });
    });
  }

  async function loadPublicShares() {
    const list = document.getElementById('kanbanShareList');
    if (!list) return;
    try {
      const data = await api(`/kanban/api/boards/${boardId}/shares`);
      renderShareRows(data.shares || []);
    } catch (err) {
      list.innerHTML = `<tr><td colspan="6" class="text-danger small">${esc(err.message || 'Freigaben konnten nicht geladen werden')}</td></tr>`;
    }
  }

  function sharePasswordValue(share) {
    if (share.password) return share.password;
    if (share.has_password) return '';
    return '';
  }

  function shareScopeBadgeHtml(s) {
    const scope = s.scope || 'board';
    if (scope === 'list') {
      return `<div class="d-flex flex-column gap-1">
        <span class="badge rounded-pill text-bg-info align-self-start"><i class="bi bi-list-ul me-1"></i>${esc(i18n.shareScopeList || 'Liste')}</span>
        ${s.scope_title ? `<span class="small fw-medium">${esc(s.scope_title)}</span>` : ''}
      </div>`;
    }
    if (scope === 'card') {
      return `<div class="d-flex flex-column gap-1">
        <span class="badge rounded-pill text-bg-warning text-dark align-self-start"><i class="bi bi-card-text me-1"></i>${esc(i18n.shareScopeCard || 'Karte')}</span>
        ${s.scope_title ? `<span class="small fw-medium">${esc(s.scope_title)}</span>` : ''}
      </div>`;
    }
    return `<span class="badge rounded-pill text-bg-primary"><i class="bi bi-kanban me-1"></i>${esc(i18n.shareScopeBoard || 'Gesamtes Board')}</span>`;
  }

  function renderShareRows(shares) {
    board.has_public_board_share = (shares || []).some((s) => (s.scope || 'board') === 'board' && s.enabled !== false);
    renderBoardMembers();
    const list = document.getElementById('kanbanShareList');
    if (!list) return;
    if (!shares.length) {
      list.innerHTML = '<tr><td colspan="6" class="text-muted small">Noch keine Freigabelinks.</td></tr>';
      return;
    }
    list.innerHTML = shares.map((s) => {
      const creator = s.created_by || {};
      const pw = sharePasswordValue(s);
      const pwDisplay = s.has_password
        ? `<div class="input-group input-group-sm kanban-share-pw-group">
             <input type="text" class="form-control form-control-sm kanban-pill-input" readonly value="${esc(pw || '••••••••')}" data-share-pw="${s.id}">
             ${pw ? `<button type="button" class="btn mod-pill-btn btn-sm" data-copy-pw="${esc(pw)}" title="Passwort kopieren"><i class="bi bi-clipboard"></i></button>` : ''}
           </div>`
        : '<span class="text-muted">—</span>';
      return `<tr data-share-id="${s.id}">
        <td>${shareScopeBadgeHtml(s)}</td>
        <td>
          <div class="d-flex align-items-center gap-2">
            ${avatarHtml(creator)}
            <div>
              <div class="fw-semibold">${esc(creator.name || '—')}</div>
              <div class="small text-muted">${esc(s.created_at_display || '')}</div>
            </div>
          </div>
        </td>
        <td>
          <div class="d-flex align-items-center gap-1 flex-wrap">
            <button type="button" class="btn btn-sm mod-pill-btn" data-copy-share="${esc(s.share_url)}">
              <i class="bi bi-clipboard me-1"></i>Kopieren
            </button>
            <code class="kanban-share-url-mini" title="${esc(s.share_url)}">${esc((s.share_url || '').replace(/^https?:\/\//, '').slice(0, 28))}…</code>
          </div>
        </td>
        <td>${pwDisplay}</td>
        <td><span class="badge rounded-pill text-bg-secondary">${esc(s.mode_label || s.mode)}</span></td>
        <td class="text-end text-nowrap">
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-edit-share="${s.id}" title="Bearbeiten"><i class="bi bi-pencil"></i></button>
          <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost text-danger" data-del-share="${s.id}" title="Löschen"><i class="bi bi-trash"></i></button>
        </td>
      </tr>`;
    }).join('');

    list.querySelectorAll('[data-copy-share]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(btn.getAttribute('data-copy-share'));
          const old = btn.innerHTML;
          btn.innerHTML = '<i class="bi bi-check2 me-1"></i>Kopiert';
          setTimeout(() => { btn.innerHTML = old; }, 1200);
        } catch (_) {
          notify(btn.getAttribute('data-copy-share'), 'info');
        }
      });
    });
    list.querySelectorAll('[data-copy-pw]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(btn.getAttribute('data-copy-pw'));
          btn.innerHTML = '<i class="bi bi-check2"></i>';
        } catch (_) { }
      });
    });
    list.querySelectorAll('[data-edit-share]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = Number(btn.getAttribute('data-edit-share'));
        const share = shares.find((x) => x.id === id);
        if (!share) return;
        document.getElementById('kanbanShareEditId').value = String(share.id);
        document.getElementById('kanbanShareEditMode').value = share.mode || 'view';
        document.getElementById('kanbanShareEditPassword').value = '';
        document.getElementById('kanbanShareClearPassword').checked = false;
        getModal('kanbanShareEditModal')?.show();
      });
    });
    list.querySelectorAll('[data-del-share]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (!(await askConfirm(i18n.deleteShareLinkConfirm || 'Freigabelink löschen?'))) return;
        try {
          await api(`/kanban/api/boards/${boardId}/shares/${btn.getAttribute('data-del-share')}`, { method: 'DELETE' });
          openShareModal();
        } catch (err) {
          notify(err.message || 'Löschen fehlgeschlagen');
        }
      });
    });
  }

  const preparedShareFiles = new Map();
  let lbToastTimer = null;

  function showShareFeedback(message, category) {
    const toastEl = document.getElementById('kanbanLightboxToast');
    if (lbRoot && !lbRoot.hidden && toastEl) {
      toastEl.textContent = String(message || '');
      toastEl.hidden = !message;
      if (lbToastTimer) clearTimeout(lbToastTimer);
      lbToastTimer = setTimeout(() => {
        toastEl.hidden = true;
      }, 4500);
      return;
    }
    notify(message, category);
  }

  function resolveShareFileDescriptor(att) {
    if (!att) return { fetchUrl: '', filename: 'file', mimeType: '' };
    return {
      fetchUrl: att.download_url || att.url || att.preview_url || '',
      filename: (att.filename || 'file').trim() || 'file',
      mimeType: att.mime_type || '',
    };
  }

  async function prepareShareFile(att) {
    if (!att || (att.is_link && !att.is_portal_file)) return null;
    const { fetchUrl, filename, mimeType } = resolveShareFileDescriptor(att);
    if (!fetchUrl || fetchUrl === '#') return null;
    const existing = preparedShareFiles.get(fetchUrl);
    if (existing) {
      return existing.promise ? existing.promise : existing;
    }
    const promise = fetch(fetchUrl, { credentials: 'same-origin' })
      .then(async (res) => {
        if (!res.ok) throw new Error('Download failed');
        const blob = await res.blob();
        const type = mimeType || blob.type || 'application/octet-stream';
        const file = new File([blob], filename, { type });
        const entry = { file, blob, filename };
        preparedShareFiles.set(fetchUrl, entry);
        return entry;
      })
      .catch(() => {
        preparedShareFiles.delete(fetchUrl);
        return null;
      });
    preparedShareFiles.set(fetchUrl, { promise });
    return promise;
  }

  function triggerBlobDownload(blob, filename) {
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = objUrl;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      try { document.body.removeChild(a); } catch (_) {}
      URL.revokeObjectURL(objUrl);
    }, 1000);
  }

  async function shareAttachmentDirectly(att) {
    if (!att) return;
    if (att.is_link && !att.is_portal_file) {
      const targetUrl = att.external_url || att.url || '';
      if (!targetUrl) return;
      if (typeof navigator.share === 'function') {
        try {
          await navigator.share({ title: att.filename || targetUrl, url: targetUrl });
          return;
        } catch (err) {
          if (err && err.name === 'AbortError') return;
        }
      }
      try {
        await navigator.clipboard.writeText(targetUrl);
        showShareFeedback(i18n.shareLinkCopied || 'Link in die Zwischenablage kopiert.', 'success');
      } catch (_) {
        showShareFeedback(targetUrl, 'info');
      }
      return;
    }

    const { fetchUrl, filename } = resolveShareFileDescriptor(att);
    if (!fetchUrl || fetchUrl === '#') return;

    try {
      let cached = preparedShareFiles.get(fetchUrl);
      if (cached && cached.file) {
        if (typeof navigator.share === 'function' && (!navigator.canShare || navigator.canShare({ files: [cached.file] }))) {
          try {
            await navigator.share({ files: [cached.file], title: filename });
            return;
          } catch (err) {
            if (err && err.name === 'AbortError') return;
          }
        }
        triggerBlobDownload(cached.blob, filename);
        showShareFeedback(i18n.shareFileUnsupported || 'Direktes Dateiteilen wird von diesem Browser nicht unterstützt – Datei wird heruntergeladen.', 'info');
        return;
      }

      const entry = await prepareShareFile(att);
      if (!entry || !entry.file) throw new Error('Download failed');

      if (typeof navigator.share === 'function' && (!navigator.canShare || navigator.canShare({ files: [entry.file] }))) {
        try {
          await navigator.share({ files: [entry.file], title: filename });
          return;
        } catch (err) {
          if (err && err.name === 'AbortError') return;
        }
      }

      triggerBlobDownload(entry.blob, filename);
      showShareFeedback(i18n.shareFileUnsupported || 'Direktes Dateiteilen wird von diesem Browser nicht unterstützt – Datei wird heruntergeladen.', 'info');
    } catch (err) {
      showShareFeedback((err && err.message) || 'Teilen fehlgeschlagen', 'danger');
    }
  }

  document.getElementById('kanbanCustomFieldsBtn')?.addEventListener('click', (e) => {
    e.preventDefault();
    openCustomFieldsModal();
  });

  document.getElementById('kanbanCfType')?.addEventListener('change', syncCustomFieldOptionsVisibility);

  document.getElementById('kanbanCfCancelEdit')?.addEventListener('click', () => resetCustomFieldForm());

  document.getElementById('kanbanCustomFieldForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const editId = (document.getElementById('kanbanCfEditId')?.value || '').trim();
    const label = (document.getElementById('kanbanCfLabel')?.value || '').trim();
    const fieldType = document.getElementById('kanbanCfType')?.value || 'text';
    const options = document.getElementById('kanbanCfOptions')?.value || '';
    const categoryRaw = document.getElementById('kanbanCfCategory')?.value || '';
    if (!label) return;
    const body = {
      label,
      field_type: fieldType,
      options,
      category_id: categoryRaw ? Number(categoryRaw) : null,
    };
    try {
      const r = editId
        ? await api(`/kanban/api/custom-fields/${editId}`, { method: 'PATCH', body })
        : await api(`/kanban/api/boards/${boardId}/custom-fields`, { method: 'POST', body });
      setCustomFields(r.custom_fields);
      renderCustomFieldsManageList();
      resetCustomFieldForm();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('kanbanCfCategoryForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = (document.getElementById('kanbanCfCategoryName')?.value || '').trim();
    if (!name) return;
    try {
      const r = await api(`/kanban/api/boards/${boardId}/custom-field-categories`, {
        method: 'POST',
        body: { name },
      });
      if (r.categories) setCustomFieldCategories(r.categories);
      else if (r.category) {
        board.custom_field_categories = [...(board.custom_field_categories || []), r.category];
      }
      document.getElementById('kanbanCfCategoryName').value = '';
      fillCategorySelect();
      renderCustomFieldsManageList();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('kanbanShareBtn')?.addEventListener('click', (e) => {
    e.preventDefault();
    openShareModal();
  });

  function applyBoardPageBackground(boardPayload) {
    const css = (boardPayload && boardPayload.background_css) || app.style.getPropertyValue('--kanban-bg');
    const img = boardPayload && boardPayload.cover_path;
    if (css) app.style.setProperty('--kanban-bg', css);
    if (img) {
      app.style.setProperty('--kanban-bg-image', `url('${img}')`);
      app.classList.add('has-bg-image');
      app.dataset.bgImageUrl = img;
    } else {
      app.style.removeProperty('--kanban-bg-image');
      app.classList.remove('has-bg-image');
      app.dataset.bgImageUrl = '';
    }
    document.querySelectorAll('#kanbanBoardBgPicker .kanban-bg-swatch').forEach((btn) => {
      btn.classList.toggle('is-active', btn.dataset.bg === ((boardPayload && boardPayload.background) || board.background));
    });
  }

  function markAppear(el) {
    if (!el || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    el.classList.remove('is-appear');
    void el.offsetWidth;
    el.classList.add('is-appear');
    const clear = () => el.classList.remove('is-appear');
    el.addEventListener('animationend', clear, { once: true });
  }

  let selectedBoardBg = board.background || 'teal';
  document.getElementById('kanbanBgBtn')?.addEventListener('click', (e) => {
    e.preventDefault();
    selectedBoardBg = board.background || 'teal';
    document.querySelectorAll('#kanbanBoardBgPicker .kanban-bg-swatch').forEach((btn) => {
      btn.classList.toggle('is-active', btn.dataset.bg === selectedBoardBg);
    });
    const input = document.getElementById('kanbanBoardBgImageInput');
    if (input) input.value = '';
    getModal('kanbanBoardBgModal')?.show();
  });

  document.querySelectorAll('#kanbanBoardBgPicker .kanban-bg-swatch').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#kanbanBoardBgPicker .kanban-bg-swatch').forEach((b) => b.classList.remove('is-active'));
      btn.classList.add('is-active');
      selectedBoardBg = btn.dataset.bg;
    });
  });

  document.getElementById('kanbanBoardBgSave')?.addEventListener('click', async () => {
    try {
      const data = await api(`/kanban/api/boards/${boardId}`, {
        method: 'PATCH',
        body: { background: selectedBoardBg },
      });
      if (data.board) {
        Object.assign(board, data.board);
        applyBoardPageBackground(data.board);
      }
      getModal('kanbanBoardBgModal')?.hide();
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('kanbanBoardBgImageUpload')?.addEventListener('click', async () => {
    const input = document.getElementById('kanbanBoardBgImageInput');
    if (!input || !input.files || !input.files[0]) return;
    const fd = new FormData();
    fd.append('file', input.files[0]);
    try {
      const headers = { 'X-Requested-With': 'XMLHttpRequest' };
      if (shareToken) headers['X-Share-Token'] = shareToken;
      const res = await fetch(`/kanban/api/boards/${boardId}/background`, {
        method: 'POST',
        body: fd,
        headers,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) throw new Error(data.error || 'Upload fehlgeschlagen');
      if (data.board) {
        Object.assign(board, data.board);
        applyBoardPageBackground(data.board);
      }
      input.value = '';
      notify(i18n.backgroundUpload || 'Hintergrund gespeichert', 'success');
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('kanbanBoardBgImageClear')?.addEventListener('click', async () => {
    try {
      const headers = { 'X-Requested-With': 'XMLHttpRequest' };
      if (shareToken) headers['X-Share-Token'] = shareToken;
      const res = await fetch(`/kanban/api/boards/${boardId}/background`, {
        method: 'DELETE',
        headers,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.success === false) throw new Error(data.error || 'Fehler');
      if (data.board) {
        Object.assign(board, data.board);
        applyBoardPageBackground(data.board);
      }
    } catch (err) {
      notify(err.message || 'Fehler');
    }
  });

  document.getElementById('kanbanOpenShareFromMenuBtn')?.addEventListener('click', (e) => {
    const dropdownToggle = document.getElementById('kanbanBoardMembers');
    if (dropdownToggle && window.bootstrap && bootstrap.Dropdown) {
      try {
        bootstrap.Dropdown.getOrCreateInstance(dropdownToggle).hide();
      } catch (_) {}
    }
    const menu = document.getElementById('kanbanBoardMembersDropdown');
    if (menu) menu.classList.remove('show');
    if (dropdownToggle) {
      dropdownToggle.classList.remove('show');
      dropdownToggle.setAttribute('aria-expanded', 'false');
    }
    openShareModal('users');
  });

  document.getElementById('kanbanAddUserForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const userSelect = document.getElementById('kanbanAddUserSelect');
    const roleSelect = document.getElementById('kanbanAddUserRole');
    const userId = userSelect?.value;
    const role = roleSelect?.value || 'member';
    if (!userId) {
      notify('Bitte einen Portalsnutzer auswählen', 'warning');
      return;
    }
    try {
      await api(`/kanban/api/boards/${boardId}/members`, {
        method: 'POST',
        body: { user_id: Number(userId), role },
      });
      notify('Board für Portalsnutzer freigegeben');
      if (userSelect) userSelect.value = '';
      loadPortalUsersShare();
    } catch (err) {
      notify(err.message || 'Freigabe fehlgeschlagen');
    }
  });

  document.getElementById('kanbanShareForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api(`/kanban/api/boards/${boardId}/shares`, {
        method: 'POST',
        body: Object.fromEntries(fd.entries()),
      });
      e.target.reset();
      setShareScopeSelection('board');
      openShareModal('links');
    } catch (err) {
      notify(err.message || 'Link konnte nicht erstellt werden');
    }
  });

  document.getElementById('kanbanShareEditForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const id = document.getElementById('kanbanShareEditId')?.value;
    if (!id) return;
    const body = {
      mode: document.getElementById('kanbanShareEditMode')?.value || 'view',
      clear_password: !!document.getElementById('kanbanShareClearPassword')?.checked,
    };
    const pw = (document.getElementById('kanbanShareEditPassword')?.value || '').trim();
    if (pw && !body.clear_password) body.password = pw;
    try {
      await api(`/kanban/api/boards/${boardId}/shares/${id}`, { method: 'PATCH', body });
      getModal('kanbanShareEditModal')?.hide();
      openShareModal('links');
    } catch (err) {
      notify(err.message || 'Speichern fehlgeschlagen');
    }
  });

  document.getElementById('kanbanSaveTemplateBtn')?.addEventListener('click', async () => {
    const name = await askPrompt(i18n.saveTemplate || 'Vorlagenname', board.title, {
      title: i18n.saveTemplate || 'Als Vorlage',
    });
    if (name == null || !String(name).trim()) return;
    try {
      await api('/kanban/api/templates', { method: 'POST', body: { board_id: boardId, name: String(name).trim() } });
      notify('Vorlage gespeichert. Beim Anlegen eines neuen Boards kannst du sie auswählen.', 'success');
    } catch (err) {
      notify(err.message || 'Vorlage konnte nicht gespeichert werden');
    }
  });

  let filterTimer = null;
  const filterState = {
    q: '',
    no_members: false,
    assigned_to_me: false,
    assignee_ids: [],
    completed: null,
    no_labels: false,
    label_ids: [],
    due: '',
    activity: '',
    collapse_empty: false,
  };

  function populateFilterOptions() {
    const memRoot = document.getElementById('kanbanFilterMembers');
    if (memRoot) {
      memRoot.innerHTML = (board.members || []).map((m) =>
        `<label class="kanban-filter-member-row">
          <input type="checkbox" data-filter-assignee="${m.id}" ${filterState.assignee_ids.includes(m.id) ? 'checked' : ''}>
          ${avatarHtml(m)}
          <span>${esc(m.name || '')}</span>
        </label>`
      ).join('');
    }
    const lbRoot = document.getElementById('kanbanFilterLabels');
    if (lbRoot) {
      lbRoot.innerHTML = (board.labels || []).map((lb) =>
        `<label class="kanban-filter-label-row">
          <input type="checkbox" data-filter-label="${lb.id}" ${filterState.label_ids.includes(lb.id) ? 'checked' : ''}>
          ${labelChipHtml(lb)}
        </label>`
      ).join('');
    }
    const kw = document.getElementById('kanbanFilterKeyword');
    if (kw) kw.value = filterState.q || '';
    const noMem = document.getElementById('kanbanFilterNoMembers');
    if (noMem) noMem.checked = !!filterState.no_members;
    const me = document.getElementById('kanbanFilterAssignedMe');
    if (me) me.checked = !!filterState.assigned_to_me;
    const done = document.getElementById('kanbanFilterCompleted');
    const notDone = document.getElementById('kanbanFilterNotCompleted');
    if (done) done.checked = filterState.completed === true;
    if (notDone) notDone.checked = filterState.completed === false;
    const noLb = document.getElementById('kanbanFilterNoLabels');
    if (noLb) noLb.checked = !!filterState.no_labels;
    document.querySelectorAll('input[name="kanbanFilterDue"]').forEach((el) => {
      el.checked = el.value === (filterState.due || '');
    });
    document.querySelectorAll('input[name="kanbanFilterActivity"]').forEach((el) => {
      el.checked = el.value === (filterState.activity || '');
    });
    const collapse = document.getElementById('kanbanFilterCollapseEmpty');
    if (collapse) collapse.checked = !!filterState.collapse_empty;
  }

  function updateSearchClearButtons() {
    const query = (filterState.q || '').trim();
    document.getElementById('kanbanBoardSearchClear')?.classList.toggle('d-none', !query);
    document.getElementById('kanbanBoardSearchClearMobile')?.classList.toggle('d-none', !query);
  }

  function readFilterState() {
    const navInput = document.getElementById('kanbanBoardSearchInput');
    const mobileInput = document.getElementById('kanbanBoardSearchInputMobile');
    const modalInput = document.getElementById('kanbanFilterKeyword');
    const qVal = (navInput?.value || mobileInput?.value || modalInput?.value || filterState.q || '').trim();
    filterState.q = qVal;
    if (navInput && navInput.value !== qVal) navInput.value = qVal;
    if (mobileInput && mobileInput.value !== qVal) mobileInput.value = qVal;
    if (modalInput && modalInput.value !== qVal) modalInput.value = qVal;
    updateSearchClearButtons();

    filterState.no_members = !!document.getElementById('kanbanFilterNoMembers')?.checked;
    filterState.assigned_to_me = !!document.getElementById('kanbanFilterAssignedMe')?.checked;
    filterState.assignee_ids = filterState.no_members
      ? []
      : Array.from(document.querySelectorAll('[data-filter-assignee]:checked')).map((el) => Number(el.dataset.filterAssignee));
    const completed = !!document.getElementById('kanbanFilterCompleted')?.checked;
    const notCompleted = !!document.getElementById('kanbanFilterNotCompleted')?.checked;
    if (completed && !notCompleted) filterState.completed = true;
    else if (notCompleted && !completed) filterState.completed = false;
    else filterState.completed = null;
    filterState.no_labels = !!document.getElementById('kanbanFilterNoLabels')?.checked;
    filterState.label_ids = filterState.no_labels
      ? []
      : Array.from(document.querySelectorAll('[data-filter-label]:checked')).map((el) => Number(el.dataset.filterLabel));
    filterState.due = document.querySelector('input[name="kanbanFilterDue"]:checked')?.value || '';
    filterState.activity = document.querySelector('input[name="kanbanFilterActivity"]:checked')?.value || '';
    filterState.collapse_empty = !!document.getElementById('kanbanFilterCollapseEmpty')?.checked;
  }

  function countActiveFilters() {
    let n = 0;
    if (filterState.q) n += 1;
    if (filterState.no_members) n += 1;
    if (filterState.assigned_to_me) n += 1;
    if (filterState.assignee_ids.length) n += 1;
    if (filterState.completed !== null) n += 1;
    if (filterState.no_labels) n += 1;
    if (filterState.label_ids.length) n += 1;
    if (filterState.due) n += 1;
    if (filterState.activity) n += 1;
    return n;
  }

  function updateFilterBadge() {
    const badge = document.getElementById('kanbanFilterBadge');
    if (!badge) return;
    const n = countActiveFilters();
    badge.hidden = n === 0;
    badge.textContent = String(n);
    document.getElementById('kanbanFilterBtn')?.classList.toggle('is-active', n > 0);
  }

  function applyInstantLocalSearch(rawQuery) {
    const query = (rawQuery || '').trim().toLowerCase();
    filterState.q = query;
    updateSearchClearButtons();

    const navInput = document.getElementById('kanbanBoardSearchInput');
    const mobileInput = document.getElementById('kanbanBoardSearchInputMobile');
    const modalInput = document.getElementById('kanbanFilterKeyword');
    if (navInput && navInput.value !== rawQuery) navInput.value = rawQuery;
    if (mobileInput && mobileInput.value !== rawQuery) mobileInput.value = rawQuery;
    if (modalInput && modalInput.value !== rawQuery) modalInput.value = rawQuery;

    updateFilterBadge();

    if (!query && countActiveFilters() === 0) {
      listsEl.querySelectorAll('.kanban-card').forEach((el) => el.classList.remove('is-filtered-out'));
      listsEl.querySelectorAll('.kanban-list-col').forEach((el) => el.classList.remove('is-collapsed-by-filter'));
      const emptyHint = document.getElementById('kanbanBoardSearchEmpty');
      if (emptyHint) emptyHint.classList.add('d-none');
      return;
    }

    if (query) {
      let totalVisibleCards = 0;
      let totalVisibleLists = 0;

      listsEl.querySelectorAll('.kanban-list-col').forEach((col) => {
        const titleEl = col.querySelector('.kanban-list-col__title');
        const listTitle = (titleEl?.textContent || '').trim().toLowerCase();
        const listMatches = Boolean(listTitle && listTitle.includes(query));

        const cards = col.querySelectorAll('.kanban-card');
        let cardMatchesInCol = 0;

        cards.forEach((cardEl) => {
          const cardObj = findCard(Number(cardEl.dataset.cardId));
          const cardText = (cardEl.textContent || '').toLowerCase();
          const deepText = (cardObj && cardObj.search_text) ? cardObj.search_text : '';
          const cardMatches = listMatches || cardText.includes(query) || deepText.includes(query);
          cardEl.classList.toggle('is-filtered-out', !cardMatches);
          if (cardMatches) cardMatchesInCol++;
        });

        const showCol = listMatches || cardMatchesInCol > 0;
        col.classList.toggle('is-collapsed-by-filter', !showCol);
        if (showCol) totalVisibleLists++;
        totalVisibleCards += cardMatchesInCol;
      });

      const emptyHint = document.getElementById('kanbanBoardSearchEmpty');
      if (emptyHint) {
        emptyHint.classList.toggle('d-none', !(totalVisibleCards === 0 && totalVisibleLists === 0));
      }
    }
  }

  async function applyFilters() {
    readFilterState();
    updateFilterBadge();
    const active = countActiveFilters() > 0;
    if (!active) {
      listsEl.querySelectorAll('.kanban-card').forEach((el) => el.classList.remove('is-filtered-out'));
      listsEl.querySelectorAll('.kanban-card-group').forEach((el) => el.classList.remove('is-filtered-out'));
      listsEl.querySelectorAll('.kanban-list-col').forEach((el) => el.classList.remove('is-collapsed-by-filter'));
      const emptyHint = document.getElementById('kanbanBoardSearchEmpty');
      if (emptyHint) emptyHint.classList.add('d-none');
      return;
    }
    try {
      const body = {
        q: filterState.q || undefined,
        no_members: filterState.no_members || undefined,
        assigned_to_me: filterState.assigned_to_me || undefined,
        assignee_ids: filterState.assignee_ids.length ? filterState.assignee_ids : undefined,
        no_labels: filterState.no_labels || undefined,
        label_ids: filterState.label_ids.length ? filterState.label_ids : undefined,
        due: filterState.due || undefined,
        activity: filterState.activity || undefined,
      };
      if (filterState.completed === true) body.completed = true;
      if (filterState.completed === false) body.completed = false;
      const data = await api(`/kanban/api/boards/${boardId}/filter`, {
        method: 'POST',
        body,
      });
      const ids = new Set(data.card_ids || []);
      const matchingListIds = new Set(data.list_ids || []);
      let totalVisibleCards = 0;
      let totalVisibleLists = 0;

      listsEl.querySelectorAll('.kanban-card').forEach((el) => {
        const isMatch = ids.has(Number(el.dataset.cardId));
        el.classList.toggle('is-filtered-out', !isMatch);
        if (isMatch) totalVisibleCards++;
      });
      const qLower = (filterState.q || '').trim().toLowerCase();
      listsEl.querySelectorAll('.kanban-card-group').forEach((grpEl) => {
        const grpCards = grpEl.querySelectorAll('.kanban-card');
        const anyGrpCardVisible = Array.from(grpCards).some((c) => !c.classList.contains('is-filtered-out'));
        const grpTitle = (grpEl.querySelector('.kanban-card-group__title')?.textContent || '').toLowerCase();
        const grpTitleMatches = Boolean(qLower && grpTitle.includes(qLower));
        grpEl.classList.toggle('is-filtered-out', !anyGrpCardVisible && !grpTitleMatches);
      });
      listsEl.querySelectorAll('.kanban-list-col').forEach((col) => {
        const colListId = Number(col.dataset.listId);
        const listMatches = matchingListIds.has(colListId);
        const cards = col.querySelectorAll('.kanban-card');
        const anyCardVisible = Array.from(cards).some((c) => !c.classList.contains('is-filtered-out'));

        if (filterState.q) {
          const showCol = listMatches || anyCardVisible;
          col.classList.toggle('is-collapsed-by-filter', !showCol);
          if (showCol) totalVisibleLists++;
        } else if (filterState.collapse_empty) {
          col.classList.toggle('is-collapsed-by-filter', cards.length > 0 && !anyCardVisible);
        } else {
          col.classList.remove('is-collapsed-by-filter');
        }
      });

      const emptyHint = document.getElementById('kanbanBoardSearchEmpty');
      if (emptyHint) {
        const showEmpty = Boolean(filterState.q && totalVisibleCards === 0 && totalVisibleLists === 0);
        emptyHint.classList.toggle('d-none', !showEmpty);
      }
    } catch (err) {
      console.warn('Kanban filter failed', err);
    }
  }

  function scheduleFilter() {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(applyFilters, 150);
  }

  document.getElementById('kanbanFilterBtn')?.addEventListener('click', () => {
    populateFilterOptions();
    getModal('kanbanFilterModal')?.show();
  });

  let notifState = {
    unread_only: true,
    notifications: [],
    unread_count: 0,
  };

  async function refreshNotificationsBadge() {
    if (isShare || shareScope !== 'board') return;
    try {
      const data = await api(`/kanban/api/boards/${boardId}/notifications/count`);
      updateNotificationsBadge(data.unread_count || 0);
    } catch (_) {}
  }

  function updateNotificationsBadge(count) {
    notifState.unread_count = count || 0;
    const badge = document.getElementById('kanbanNotificationsBadge');
    const headerBadge = document.getElementById('kanbanNotificationsHeaderBadge');
    const bellIcon = document.getElementById('kanbanNotificationsBellIcon');

    if (badge) {
      if (notifState.unread_count > 0) {
        badge.textContent = notifState.unread_count > 99 ? '99+' : notifState.unread_count;
        badge.style.display = 'inline-block';
      } else {
        badge.style.display = 'none';
      }
    }
    if (headerBadge) {
      if (notifState.unread_count > 0) {
        headerBadge.textContent = `${notifState.unread_count} neu`;
        headerBadge.style.display = 'inline-block';
      } else {
        headerBadge.style.display = 'none';
      }
    }
    if (bellIcon) {
      if (notifState.unread_count > 0) {
        bellIcon.className = 'bi bi-bell-fill text-warning';
      } else {
        bellIcon.className = 'bi bi-bell';
      }
    }
  }

  async function loadNotifications() {
    const feed = document.getElementById('kanbanNotificationsFeed');
    if (!feed) return;
    feed.innerHTML = '<div class="text-center text-muted py-4 small"><div class="spinner-border spinner-border-sm text-primary me-2" role="status"></div>Lade Benachrichtigungen…</div>';

    try {
      const params = new URLSearchParams();
      if (notifState.unread_only) params.set('unread_only', '1');
      params.set('limit', '50');

      const data = await api(`/kanban/api/boards/${boardId}/notifications?${params.toString()}`);
      notifState.notifications = data.notifications || [];
      updateNotificationsBadge(data.unread_count);
      renderNotifications();
    } catch (err) {
      feed.innerHTML = `<div class="text-center text-danger py-4 small">${esc(err.message || 'Benachrichtigungen konnten nicht geladen werden.')}</div>`;
    }
  }

  function renderNotifications() {
    const feed = document.getElementById('kanbanNotificationsFeed');
    if (!feed) return;

    if (!notifState.notifications.length) {
      feed.innerHTML = `
        <div class="text-center text-muted py-5">
          <i class="bi bi-bell-slash fs-1 d-block mb-2 text-secondary opacity-50"></i>
          <div class="fw-semibold small">${notifState.unread_only ? 'Keine ungelesenen Benachrichtigungen' : 'Noch keine Benachrichtigungen'}</div>
          <div class="small text-muted mt-1">${notifState.unread_only ? 'Alle Aktivitäten auf diesem Board wurden gelesen.' : 'Sobald Karten verschoben oder bearbeitet werden, siehst du es hier.'}</div>
        </div>
      `;
      return;
    }

    feed.innerHTML = notifState.notifications.map((item) => {
      const isUnread = !item.is_read;
      const cardTitle = item.card_title || `Board: ${item.board_title}`;
      const subtitle = item.card_title
        ? `${esc(item.board_title)}${item.list_title ? ` · ${esc(item.list_title)}` : ''}`
        : 'Board-Aktivität';

      return `
        <div class="kanban-notif-card card mb-2 ${isUnread ? 'is-unread' : ''} ${item.is_for_me ? 'is-for-me' : ''}"
             data-notif-id="${item.id}"
             ${item.card_id ? `data-card-id="${item.card_id}"` : ''}
             role="button"
             tabindex="0">
          <div class="card-header bg-transparent py-2 px-3 border-bottom-0 d-flex align-items-start justify-content-between gap-2">
            <div class="min-width-0">
              <div class="kanban-notif-card__title fw-semibold text-truncate" title="${esc(cardTitle)}">
                ${item.card_id ? `<i class="bi bi-card-text me-1 opacity-75"></i>` : `<i class="bi bi-kanban me-1 opacity-75"></i>`}
                ${esc(cardTitle)}
              </div>
              <div class="kanban-notif-card__subtitle text-truncate">${subtitle}</div>
            </div>
            <div class="d-flex align-items-center gap-1">
              ${isUnread ? '<span class="kanban-notif-card__dot" title="Ungelesen"></span>' : ''}
            </div>
          </div>
          <div class="card-body py-2 px-3 pt-0">
            <div class="d-flex align-items-start gap-2 mt-1">
              ${avatarHtml(item.actor)}
              <div class="flex-grow-1 min-width-0">
                <div class="small fw-semibold text-truncate">${esc(item.actor ? item.actor.name : 'Jemand')}</div>
                <div class="small text-body kanban-notif-card__action">${esc(item.action_text)}</div>
                <div class="kanban-notif-card__time mt-1 text-muted">${esc(item.created_at_relative || item.created_at_display || '')}</div>
              </div>
            </div>
          </div>
        </div>
      `;
    }).join('');

    feed.querySelectorAll('.kanban-notif-card').forEach((el) => {
      el.addEventListener('click', async () => {
        const notifId = Number(el.dataset.notifId);
        const cardId = el.dataset.cardId ? Number(el.dataset.cardId) : null;

        if (el.classList.contains('is-unread')) {
          el.classList.remove('is-unread');
          const dot = el.querySelector('.kanban-notif-card__dot');
          if (dot) dot.remove();
          const target = notifState.notifications.find((n) => n.id === notifId);
          if (target) target.is_read = true;
          try {
            const res = await api(`/kanban/api/boards/${boardId}/notifications/mark_read`, {
              method: 'POST',
              body: { activity_id: notifId },
            });
            updateNotificationsBadge(res.unread_count);
          } catch (_) {}
        }

        if (cardId) {
          openCard(cardId);
          hideNotificationsPanel();
        }
      });
    });
  }

  function hideNotificationsPanel() {
    const btn = document.getElementById('kanbanNotificationsBtn');
    if (btn && window.bootstrap && bootstrap.Dropdown) {
      const dd = bootstrap.Dropdown.getInstance(btn);
      if (dd) dd.hide();
    }
  }

  const notifBtn = document.getElementById('kanbanNotificationsBtn');
  if (notifBtn) {
    notifBtn.addEventListener('show.bs.dropdown', () => {
      loadNotifications();
    });
  }
  document.getElementById('kanbanNotificationsPanel')?.addEventListener('show.bs.dropdown', () => {
    loadNotifications();
  });
  document.getElementById('kanbanNotificationsCloseBtn')?.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    hideNotificationsPanel();
  });

  document.getElementById('kanbanNotificationsUnreadOnly')?.addEventListener('change', (e) => {
    notifState.unread_only = e.target.checked;
    loadNotifications();
  });

  document.getElementById('kanbanNotificationsMarkAllRead')?.addEventListener('click', async () => {
    try {
      const res = await api(`/kanban/api/boards/${boardId}/notifications/mark_read`, {
        method: 'POST',
        body: { all: true },
      });
      notify('Alle Benachrichtigungen als gelesen markiert', 'info');
      updateNotificationsBadge(res.unread_count);
      notifState.notifications.forEach((n) => { n.is_read = true; });
      if (notifState.unread_only) {
        notifState.notifications = [];
      }
      renderNotifications();
    } catch (err) {
      notify(err.message || 'Fehler beim Markieren', 'danger');
    }
  });

  async function loadBoardActivity() {
    loadNotifications();
  }

  document.getElementById('kanbanFilterReset')?.addEventListener('click', () => {
    filterState.q = '';
    const navInput = document.getElementById('kanbanBoardSearchInput');
    const mobileInput = document.getElementById('kanbanBoardSearchInputMobile');
    if (navInput) navInput.value = '';
    if (mobileInput) mobileInput.value = '';
    updateSearchClearButtons();
    filterState.no_members = false;
    filterState.assigned_to_me = false;
    filterState.assignee_ids = [];
    filterState.completed = null;
    filterState.no_labels = false;
    filterState.label_ids = [];
    filterState.due = '';
    filterState.activity = '';
    filterState.collapse_empty = false;
    populateFilterOptions();
    applyFilters();
  });

  document.getElementById('kanbanFilterApply')?.addEventListener('click', () => {
    applyFilters();
  });

  document.getElementById('kanbanFilterPanel')?.addEventListener('input', scheduleFilter);
  document.getElementById('kanbanFilterPanel')?.addEventListener('change', (ev) => {
    const t = ev.target;
    if (!t) return;
    if (t.id === 'kanbanFilterCompleted' && t.checked) {
      const other = document.getElementById('kanbanFilterNotCompleted');
      if (other) other.checked = false;
    }
    if (t.id === 'kanbanFilterNotCompleted' && t.checked) {
      const other = document.getElementById('kanbanFilterCompleted');
      if (other) other.checked = false;
    }
    if (t.id === 'kanbanFilterNoMembers' && t.checked) {
      document.querySelectorAll('[data-filter-assignee]').forEach((el) => { el.checked = false; });
      const me = document.getElementById('kanbanFilterAssignedMe');
      if (me) me.checked = false;
    }
    if ((t.dataset && t.dataset.filterAssignee) || t.id === 'kanbanFilterAssignedMe') {
      if (t.checked) {
        const none = document.getElementById('kanbanFilterNoMembers');
        if (none) none.checked = false;
      }
    }
    if (t.id === 'kanbanFilterNoLabels' && t.checked) {
      document.querySelectorAll('[data-filter-label]').forEach((el) => { el.checked = false; });
    }
    if (t.dataset && t.dataset.filterLabel && t.checked) {
      const none = document.getElementById('kanbanFilterNoLabels');
      if (none) none.checked = false;
    }
    scheduleFilter();
  });

  const navSearchInput = document.getElementById('kanbanBoardSearchInput');
  const mobileSearchInput = document.getElementById('kanbanBoardSearchInputMobile');
  const navSearchClear = document.getElementById('kanbanBoardSearchClear');
  const mobileSearchClear = document.getElementById('kanbanBoardSearchClearMobile');
  const mobileSearchBtn = document.getElementById('kanbanMobileSearchBtn');
  const mobileSearchWrap = document.getElementById('kanbanMobileSearchWrap');

  [navSearchInput, mobileSearchInput].filter(Boolean).forEach((input) => {
    input.addEventListener('input', () => {
      applyInstantLocalSearch(input.value);
      scheduleFilter();
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && input.value) {
        e.preventDefault();
        applyInstantLocalSearch('');
        applyFilters();
      }
    });
  });

  [navSearchClear, mobileSearchClear].filter(Boolean).forEach((btn) => {
    btn.addEventListener('click', () => {
      applyInstantLocalSearch('');
      applyFilters();
      if (navSearchInput) navSearchInput.focus();
    });
  });

  mobileSearchBtn?.addEventListener('click', () => {
    if (!mobileSearchWrap) return;
    const isHidden = mobileSearchWrap.classList.contains('d-none');
    mobileSearchWrap.classList.toggle('d-none', !isHidden);
    if (isHidden && mobileSearchInput) {
      mobileSearchInput.focus();
    }
  });

  const boardTopbar = document.getElementById('kanbanBoardTopbar');
  const topbarToggleBtn = document.getElementById('kanbanTopbarToggleBtn');
  const topbarToggleDot = document.getElementById('kanbanTopbarToggleDot');
  const filterBadgeEl = document.getElementById('kanbanFilterBadge');
  const notifBadgeEl = document.getElementById('kanbanNotificationsBadge');

  function syncTopbarToggleDot() {
    if (!topbarToggleDot || !boardTopbar) return;
    const isExpanded = boardTopbar.classList.contains('is-mobile-expanded');
    const hasFilter = filterBadgeEl ? !filterBadgeEl.hidden : false;
    const hasNotif = notifBadgeEl ? !notifBadgeEl.hidden : false;
    topbarToggleDot.classList.toggle('d-none', isExpanded || (!hasFilter && !hasNotif));
  }

  topbarToggleBtn?.addEventListener('click', () => {
    if (!boardTopbar) return;
    const expanded = boardTopbar.classList.toggle('is-mobile-expanded');
    topbarToggleBtn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    syncTopbarToggleDot();
  });

  if (topbarToggleDot && (filterBadgeEl || notifBadgeEl)) {
    const badgeObserver = new MutationObserver(syncTopbarToggleDot);
    if (filterBadgeEl) badgeObserver.observe(filterBadgeEl, { attributes: true, attributeFilter: ['hidden'] });
    if (notifBadgeEl) badgeObserver.observe(notifBadgeEl, { attributes: true, attributeFilter: ['hidden'] });
    syncTopbarToggleDot();
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling() {
    if (pollTimer || sseLive || document.hidden) return;
    pollTimer = setInterval(() => {
      if (document.hidden || isBoardBusy() || sseLive) return;
      refreshBoard();
    }, 8000);
  }

  function disconnectSSE() {
    stopPolling();
    if (eventSource) {
      try { eventSource.close(); } catch (_) { }
      eventSource = null;
    }
    sseLive = false;
    releasePageSse();
  }

  function connectSSE() {
    if (document.hidden) return;
    const url = app.dataset.sseUrl;
    if (!url || !window.EventSource) {
      startPolling();
      return;
    }
    if (eventSource && eventSource.readyState !== EventSource.CLOSED) {
      return;
    }
    try {
      const es = new EventSource(url);
      eventSource = es;
      holdPageSse();
      es.addEventListener('connected', () => {
        sseLive = true;
        stopPolling();
      });
      es.onerror = () => {
        if (es.readyState === EventSource.CLOSED) {
          if (eventSource === es) eventSource = null;
          sseLive = false;
          releasePageSse();
          if (!document.hidden) startPolling();
        }
      };
      es.onmessage = (ev) => {
        if (ignoreSSE) return;
        try {
          handleLiveEvent(JSON.parse(ev.data));
        } catch (_) { }
      };
      ['kanban:card_created', 'kanban:card_updated', 'kanban:card_moved', 'kanban:card_deleted',
        'kanban:list_created', 'kanban:list_updated', 'kanban:list_deleted', 'kanban:lists_reordered',
        'kanban:group_created', 'kanban:group_updated', 'kanban:group_deleted',
        'kanban:board_updated', 'kanban:label_created', 'kanban:members_updated',
        'kanban:custom_field_created', 'kanban:custom_field_updated', 'kanban:custom_field_deleted',
        'kanban:activity_added'].forEach((name) => {
        es.addEventListener(name, (ev) => {
          if (ignoreSSE) return;
          try { handleLiveEvent({ event: name, data: JSON.parse(ev.data) }); } catch (_) {}
        });
      });
    } catch (_) {
      eventSource = null;
      releasePageSse();
      startPolling();
    }
  }

  let notifRefreshTimer = null;
  function scheduleNotificationsRefresh() {
    if (notifRefreshTimer) clearTimeout(notifRefreshTimer);
    notifRefreshTimer = setTimeout(() => {
      notifRefreshTimer = null;
      refreshNotificationsBadge();
      const notifPanel = document.getElementById('kanbanNotificationsPanel');
      if (notifPanel && notifPanel.classList.contains('show')) {
        loadNotifications();
      }
    }, 800);
  }

  function handleLiveEvent(msg) {
    const event = msg.event || '';
    const data = msg.data || msg;

    scheduleNotificationsRefresh();

    if (event.includes('activity_added')) {
      return;
    }
    if (event.includes('label_created') && data.id) {
      board.labels = board.labels || [];
      if (!board.labels.some((l) => l.id === data.id)) board.labels.push(data);
      return;
    }
    if (event.includes('custom_field')) {
      refreshBoard();
      return;
    }
    if (event.includes('members_updated')) {
      refreshBoard();
      return;
    }
    if (event.includes('group_deleted') && data.id) {
      for (const l of board.lists || []) {
        l.groups = (l.groups || []).filter((g) => g.id !== data.id);
        (l.cards || []).forEach((c) => {
          if (c.group_id === data.id) c.group_id = null;
        });
      }
      renderBoard();
      return;
    }
    if ((event.includes('group_created') || event.includes('group_updated')) && data.id && data.list_id) {
      const lst = findList(data.list_id);
      if (lst) {
        lst.groups = lst.groups || [];
        const idx = lst.groups.findIndex((g) => g.id === data.id);
        if (idx !== -1) lst.groups[idx] = data;
        else lst.groups.push(data);
        lst.groups.sort((a, b) => ((a.position ?? 0) - (b.position ?? 0)) || (a.id - b.id));
        renderBoard();
      }
      return;
    }
    if (event.includes('list_deleted') && data.id) {
      board.lists = (board.lists || []).filter((l) => l.id !== data.id);
      renderBoard();
      return;
    }
    if (event.includes('card_deleted') || (data.id && event.includes('deleted') && !data.list_id)) {
      for (const l of board.lists) {
        l.cards = (l.cards || []).filter((c) => c.id !== (data.id || data.card_id));
      }
      renderBoard();
      return;
    }
    if (event.includes('card_') && data.id && data.list_id) {
      upsertCardLocal(data);
      renderBoard();
      return;
    }
    if (data.list_id || data.cards || (data.title && data.card_count != null)) {
      refreshBoard();
      return;
    }
    if (data.id && data.list_id) {
      upsertCardLocal(data);
      renderBoard();
    }
  }

  let lastBoardEtag = null;

  async function refreshBoard() {
    if (shareScope === 'card' && sharedCardId) {
      try {
        const card = await api(`/kanban/api/cards/${sharedCardId}`);
        if (card && card.id) {
          board.shared_card = card;
          renderBoard();
        }
      } catch (_) { }
      return;
    }
    if (shareScope !== 'board') return;
    try {
      const headers = { 'X-Requested-With': 'XMLHttpRequest' };
      if (shareToken) headers['X-Share-Token'] = shareToken;
      if (lastBoardEtag) headers['If-None-Match'] = lastBoardEtag;
      const res = await fetch(`/kanban/api/boards/${boardId}`, { headers });
      if (res.status === 304 || !res.ok) return;
      const etag = res.headers.get('ETag');
      if (etag) lastBoardEtag = etag;
      const data = await res.json();
      if (data.lists) {
        board.lists = data.lists;
        board.labels = data.labels || board.labels;
        board.members = data.members || board.members;
        if (data.custom_fields) board.custom_fields = data.custom_fields;
        renderBoard();
      }
    } catch (_) { }
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      disconnectSSE();
      return;
    }
    if (ignoreSSE) return;
    refreshBoard();
    if (shareScope === 'board') refreshNotificationsBadge();
    connectSSE();
    if (!sseLive) startPolling();
  });

  if (new URLSearchParams(window.location.search).get('share') === '1' && canManage) {
    setTimeout(openShareModal, 400);
  }

  const params = new URLSearchParams(window.location.search);
  if (params.get('card')) {
    setTimeout(() => openCard(Number(params.get('card'))), 300);
  }

  const notifModeSelect = document.getElementById('kanbanBoardNotifModeSelect');
  if (notifModeSelect && !isShare) {
    (async () => {
      try {
        const res = await api(`/kanban/api/boards/${boardId}/notification-preference`);
        if (res && res.mode) notifModeSelect.value = res.mode;
      } catch (_) { }
    })();
    notifModeSelect.addEventListener('change', async () => {
      try {
        await api(`/kanban/api/boards/${boardId}/notification-preference`, {
          method: 'PATCH',
          body: { mode: notifModeSelect.value },
        });
      } catch (err) {
        notify(err.message || 'Fehler beim Speichern', 'danger');
      }
    });
  }

  let transferCtx = null;
  let transferTargetsCache = null;

  async function openTransferModal(ctx) {
    if (isShare) return;
    transferCtx = ctx;
    const modalEl = document.getElementById('kanbanTransferModal');
    if (!modalEl) return;

    const titleEl = document.getElementById('kanbanTransferModalTitle');
    const titleGroup = document.getElementById('kanbanTransferTitleGroup');
    const titleInput = document.getElementById('kanbanTransferTitleInput');
    const boardGroup = document.getElementById('kanbanTransferBoardGroup');
    const boardSelect = document.getElementById('kanbanTransferBoardSelect');
    const listGroup = document.getElementById('kanbanTransferListGroup');
    const listSelect = document.getElementById('kanbanTransferListSelect');
    const cardGroup = document.getElementById('kanbanTransferCardGroup');
    const cardSelect = document.getElementById('kanbanTransferCardSelect');
    const posGroup = document.getElementById('kanbanTransferPosGroup');
    const posSelect = document.getElementById('kanbanTransferPosSelect');
    const visGroup = document.getElementById('kanbanTransferVisibilityGroup');
    const visSelect = document.getElementById('kanbanTransferVisibilitySelect');
    const teamGroup = document.getElementById('kanbanTransferTeamGroup');
    const teamSelect = document.getElementById('kanbanTransferTeamSelect');

    [titleGroup, boardGroup, listGroup, cardGroup, posGroup, visGroup, teamGroup].forEach((g) => {
      if (g) g.hidden = true;
    });

    const titleMap = {
      'card:copy': ctx.fromTemplate
        ? (i18n.createFromTemplate || 'Karte aus Vorlage erstellen')
        : (i18n.copyCard || 'Karte kopieren'),
      'card:move': i18n.moveCard || 'Karte verschieben',
      'list:copy': i18n.copyList || 'Liste kopieren',
      'list:move': i18n.moveList || 'Liste verschieben',
      'checklist:copy': i18n.copyChecklist || 'Checkliste kopieren',
      'checklist:move': i18n.moveChecklist || 'Checkliste verschieben',
      'board:copy': i18n.copyBoard || 'Board kopieren',
      'board:move': i18n.moveBoard || 'Board verschieben',
    };
    if (titleEl) titleEl.textContent = titleMap[`${ctx.kind}:${ctx.action}`] || 'Aktion';

    try {
      const includeCards = ctx.kind === 'checklist' ? '?include_cards=1' : '';
      transferTargetsCache = await api(`/kanban/api/transfer-targets${includeCards}`);
    } catch (err) {
      notify(err.message || 'Fehler beim Laden der Ziele', 'danger');
      return;
    }

    const boardsList = (transferTargetsCache && transferTargetsCache.boards) || [];

    function populatePositions(count, includeEnd = true) {
      if (!posSelect) return;
      const total = includeEnd ? count + 1 : Math.max(1, count);
      posSelect.innerHTML = '';
      for (let i = 0; i < total; i++) {
        const opt = document.createElement('option');
        opt.value = String(i);
        opt.textContent = String(i + 1);
        posSelect.appendChild(opt);
      }
      posSelect.value = String(total - 1);
    }

    function populateCardsForList(bObj, listId) {
      if (!cardSelect) return;
      const lObj = (bObj && bObj.lists || []).find((l) => Number(l.id) === Number(listId));
      const cardsArr = (lObj && lObj.cards) || [];
      cardSelect.innerHTML = cardsArr.map((c) => `<option value="${c.id}">${esc(c.title)}</option>`).join('');
      if (ctx.kind === 'checklist' && currentCardId && cardsArr.some((c) => Number(c.id) === Number(currentCardId))) {
        cardSelect.value = String(currentCardId);
      }
    }

    function populateListsForBoard(bId) {
      if (!listSelect) return;
      const bObj = boardsList.find((b) => Number(b.id) === Number(bId));
      const listsArr = (bObj && bObj.lists) || [];
      listSelect.innerHTML = listsArr.map((l) => `<option value="${l.id}">${esc(l.title)}</option>`).join('');
      if (ctx.kind === 'list') {
        populatePositions(listsArr.length, ctx.action === 'copy' || Number(bId) !== Number(boardId));
      } else if (ctx.kind === 'checklist' && listSelect.value) {
        populateCardsForList(bObj, listSelect.value);
      }
    }

    if (boardSelect) {
      boardSelect.innerHTML = boardsList.map((b) => `<option value="${b.id}">${esc(b.title)}</option>`).join('');
      if (boardsList.some((b) => Number(b.id) === Number(boardId))) {
        boardSelect.value = String(boardId);
      }
      boardSelect.onchange = () => populateListsForBoard(boardSelect.value);
    }
    if (listSelect) {
      listSelect.onchange = () => {
        if (ctx.kind === 'checklist') {
          const bObj = boardsList.find((b) => Number(b.id) === Number(boardSelect.value));
          populateCardsForList(bObj, listSelect.value);
        }
      };
    }

    if (ctx.kind === 'card') {
      if (ctx.action === 'copy' && titleGroup && titleInput) {
        titleGroup.hidden = false;
        const srcCard = findCard(ctx.id) || (currentCardDetail && Number(currentCardDetail.id) === Number(ctx.id) ? currentCardDetail : null);
        titleInput.value = srcCard ? (ctx.fromTemplate ? srcCard.title : `${srcCard.title} (Kopie)`) : '';
      }
      if (boardGroup) boardGroup.hidden = false;
      if (listGroup) listGroup.hidden = false;
      populateListsForBoard(boardSelect.value);
      if (currentCardDetail && listSelect && Number(boardSelect.value) === Number(boardId)) {
        listSelect.value = String(currentCardDetail.list_id);
      }
    } else if (ctx.kind === 'list') {
      if (ctx.action === 'copy' && titleGroup && titleInput) {
        titleGroup.hidden = false;
        const srcList = (board.lists || []).find((l) => Number(l.id) === Number(ctx.id));
        titleInput.value = srcList ? `${srcList.title} (Kopie)` : '';
      }
      if (boardGroup) boardGroup.hidden = false;
      if (posGroup) posGroup.hidden = false;
      populateListsForBoard(boardSelect.value);
    } else if (ctx.kind === 'checklist') {
      if (boardGroup) boardGroup.hidden = false;
      if (listGroup) listGroup.hidden = false;
      if (cardGroup) cardGroup.hidden = false;
      populateListsForBoard(boardSelect.value);
    } else if (ctx.kind === 'board') {
      if (ctx.action === 'copy' && titleGroup && titleInput) {
        titleGroup.hidden = false;
        titleInput.value = `${board.title || ''} (Kopie)`;
      }
      if (visGroup && visSelect) {
        visGroup.hidden = false;
        const allowed = (transferTargetsCache && transferTargetsCache.allowed_visibilities) || ['private'];
        Array.from(visSelect.options).forEach((o) => {
          o.hidden = !allowed.includes(o.value);
        });
        visSelect.value = allowed.includes(board.visibility) ? board.visibility : allowed[0];
        const teamsArr = (transferTargetsCache && transferTargetsCache.teams) || [];
        if (teamSelect) {
          teamSelect.innerHTML = teamsArr.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join('');
          if (board.team_id) teamSelect.value = String(board.team_id);
        }
        const syncTeamVis = () => {
          if (teamGroup) teamGroup.hidden = visSelect.value !== 'team';
        };
        visSelect.onchange = syncTeamVis;
        syncTeamVis();
      }
    }

    getModal('kanbanTransferModal')?.show();
    if (window.InventoryPillSelect) {
      [boardSelect, listSelect, cardSelect, posSelect, visSelect, teamSelect].forEach((sel) => {
        if (sel) window.InventoryPillSelect.sync(sel);
      });
    }
  }

  document.getElementById('kanbanTransferForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!transferCtx) return;
    const { kind, action, id, fromTemplate } = transferCtx;
    const titleVal = (document.getElementById('kanbanTransferTitleInput')?.value || '').trim();
    const targetBoardId = Number(document.getElementById('kanbanTransferBoardSelect')?.value || 0);
    const targetListId = Number(document.getElementById('kanbanTransferListSelect')?.value || 0);
    const targetCardId = Number(document.getElementById('kanbanTransferCardSelect')?.value || 0);
    const posVal = document.getElementById('kanbanTransferPosSelect')?.value;
    const visVal = document.getElementById('kanbanTransferVisibilitySelect')?.value;
    const teamVal = document.getElementById('kanbanTransferTeamSelect')?.value;

    try {
      if (kind === 'card' && action === 'copy') {
        const res = await api(`/kanban/api/cards/${id}/copy`, {
          method: 'POST',
          body: { target_list_id: targetListId, title: titleVal || undefined },
        });
        if (targetBoardId === Number(boardId)) await refreshBoard();
        if (fromTemplate && targetBoardId === Number(boardId) && res && res.card && res.card.id) {
          getModal('kanbanTransferModal')?.hide();
          notify(i18n.transferSuccess || 'Erfolgreich durchgeführt', 'success');
          await openCard(res.card.id);
          return;
        }
      } else if (kind === 'card' && action === 'move') {
        await api(`/kanban/api/cards/${id}/move`, {
          method: 'POST',
          body: { target_list_id: targetListId },
        });
        getModal('kanbanCardModal')?.hide();
        await refreshBoard();
      } else if (kind === 'list' && action === 'copy') {
        await api(`/kanban/api/lists/${id}/copy`, {
          method: 'POST',
          body: { target_board_id: targetBoardId, title: titleVal || undefined, position: posVal !== '' ? Number(posVal) : undefined },
        });
        if (targetBoardId === Number(boardId)) await refreshBoard();
      } else if (kind === 'list' && action === 'move') {
        await api(`/kanban/api/lists/${id}/move`, {
          method: 'POST',
          body: { target_board_id: targetBoardId, position: posVal !== '' ? Number(posVal) : undefined },
        });
        await refreshBoard();
      } else if (kind === 'checklist' && action === 'copy') {
        const res = await api(`/kanban/api/checklists/${id}/copy`, {
          method: 'POST',
          body: { target_card_id: targetCardId },
        });
        if (targetCardId === Number(currentCardId) && res && res.card) {
          openCard(currentCardId);
        }
      } else if (kind === 'checklist' && action === 'move') {
        await api(`/kanban/api/checklists/${id}/move`, {
          method: 'POST',
          body: { target_card_id: targetCardId },
        });
        if (currentCardId) openCard(currentCardId);
      } else if (kind === 'board' && action === 'copy') {
        const res = await api(`/kanban/api/boards/${boardId}/copy`, {
          method: 'POST',
          body: { title: titleVal || undefined, visibility: visVal, team_id: visVal === 'team' && teamVal ? Number(teamVal) : null },
        });
        getModal('kanbanTransferModal')?.hide();
        if (res && res.board_url) {
          window.location.href = res.board_url;
          return;
        }
      } else if (kind === 'board' && action === 'move') {
        await api(`/kanban/api/boards/${boardId}/move`, {
          method: 'POST',
          body: { visibility: visVal, team_id: visVal === 'team' && teamVal ? Number(teamVal) : null },
        });
      }
      getModal('kanbanTransferModal')?.hide();
      notify(i18n.transferSuccess || 'Erfolgreich durchgeführt', 'success');
    } catch (err) {
      notify(err.message || 'Fehler', 'danger');
    }
  });

  document.getElementById('cardCopyBtn')?.addEventListener('click', () => {
    if (currentCardId) openTransferModal({ kind: 'card', action: 'copy', id: currentCardId });
  });
  document.getElementById('cardCreateFromTemplateBtn')?.addEventListener('click', () => {
    if (currentCardId) openTransferModal({ kind: 'card', action: 'copy', id: currentCardId, fromTemplate: true });
  });
  document.getElementById('cardToggleTemplateBtn')?.addEventListener('click', async () => {
    if (!currentCardId || !currentCardDetail) return;
    try {
      const nextVal = !currentCardDetail.is_template;
      const r = await api(`/kanban/api/cards/${currentCardId}`, {
        method: 'PATCH',
        body: { is_template: nextVal },
      });
      if (r && r.card) {
        upsertCardLocal(r.card);
        renderBoard();
        openCard(currentCardId);
      }
    } catch (err) {
      notify(err.message || 'Fehler', 'danger');
    }
  });
  document.getElementById('cardMoveBtn')?.addEventListener('click', () => {
    if (currentCardId) openTransferModal({ kind: 'card', action: 'move', id: currentCardId });
  });

  function openCardGroupAssignModal(showInlineCreate) {
    if (!currentCardId || !currentCardDetail) return;
    const list = findList(currentCardDetail.list_id);
    if (!list) return;
    const optionsEl = document.getElementById('kanbanCardGroupOptions');
    const inlineForm = document.getElementById('kanbanCardGroupInlineForm');
    const inlineInput = document.getElementById('kanbanCardGroupInlineInput');
    if (!optionsEl) return;
    const groups = list.groups || [];
    const currentGid = currentCardDetail.group_id ?? null;
    const items = [
      `<button type="button" class="btn mod-pill-btn text-start d-flex align-items-center justify-content-between${!currentGid ? ' active' : ''}" data-assign-group-id="">
        <span><i class="bi bi-x-circle me-2"></i>${esc(i18n.noGroup || 'Keine Gruppe')}</span>
        ${!currentGid ? '<i class="bi bi-check2"></i>' : ''}
      </button>`,
      ...groups.map((g) => {
        const isCurrent = currentGid === g.id;
        return `<button type="button" class="btn mod-pill-btn text-start d-flex align-items-center justify-content-between${isCurrent ? ' active' : ''}" data-assign-group-id="${g.id}">
          <span class="text-truncate"><i class="bi bi-collection me-2"></i>${esc(g.title)}</span>
          ${isCurrent ? '<i class="bi bi-check2"></i>' : ''}
        </button>`;
      }),
    ];
    optionsEl.innerHTML = items.join('');
    if (inlineForm) inlineForm.hidden = !showInlineCreate;
    if (inlineInput) inlineInput.value = '';
    getModal('kanbanCardGroupModal')?.show();
    if (showInlineCreate && inlineInput) {
      setTimeout(() => inlineInput.focus(), 180);
    }
  }

  document.getElementById('cardCreateGroupBtn')?.addEventListener('click', () => openCardGroupAssignModal(true));
  document.getElementById('cardAssignGroupBtn')?.addEventListener('click', () => openCardGroupAssignModal(false));
  document.getElementById('kanbanCardGroupNewBtn')?.addEventListener('click', () => {
    const inlineForm = document.getElementById('kanbanCardGroupInlineForm');
    const inlineInput = document.getElementById('kanbanCardGroupInlineInput');
    if (inlineForm) inlineForm.hidden = false;
    if (inlineInput) {
      inlineInput.value = '';
      setTimeout(() => inlineInput.focus(), 0);
    }
  });
  document.getElementById('kanbanCardGroupInlineCancel')?.addEventListener('click', () => {
    const inlineForm = document.getElementById('kanbanCardGroupInlineForm');
    if (inlineForm) inlineForm.hidden = true;
  });
  document.getElementById('kanbanCardGroupInlineForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!currentCardId || !currentCardDetail) return;
    const listId = currentCardDetail.list_id;
    const list = findList(listId);
    const inlineInput = document.getElementById('kanbanCardGroupInlineInput');
    const title = (inlineInput && inlineInput.value || '').trim();
    if (!list || !title) return;
    ignoreSSE = true;
    try {
      const data = await api(`/kanban/api/lists/${listId}/groups`, {
        method: 'POST',
        body: { title, card_id: currentCardId },
      });
      if (data.group) {
        list.groups = list.groups || [];
        list.groups.push(data.group);
      }
      if (data.card) {
        upsertCardLocal(data.card);
      }
      renderBoard();
      getModal('kanbanCardGroupModal')?.hide();
    } catch (err) {
      notify(err.message || 'Gruppe konnte nicht erstellt werden');
    } finally {
      ignoreSSE = false;
    }
  });
  document.getElementById('kanbanCardGroupOptions')?.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-assign-group-id]');
    if (!btn || !currentCardId) return;
    const raw = btn.getAttribute('data-assign-group-id');
    const groupId = raw ? Number(raw) : null;
    ignoreSSE = true;
    try {
      const r = await api(`/kanban/api/cards/${currentCardId}`, {
        method: 'PATCH',
        body: { group_id: groupId },
      });
      if (r && r.card) {
        upsertCardLocal(r.card);
        renderBoard();
      }
      getModal('kanbanCardGroupModal')?.hide();
    } catch (err) {
      notify(err.message || 'Fehler');
    } finally {
      ignoreSSE = false;
    }
  });
  document.getElementById('kanbanBoardCopyBtn')?.addEventListener('click', () => {
    openTransferModal({ kind: 'board', action: 'copy', id: boardId });
  });
  document.getElementById('kanbanBoardMoveBtn')?.addEventListener('click', () => {
    openTransferModal({ kind: 'board', action: 'move', id: boardId });
  });

  const lbRoot = document.getElementById('kanbanImageLightbox');
  const lbStage = document.getElementById('kanbanLightboxStage');
  const lbImg = document.getElementById('kanbanLightboxImg');
  const lbPdf = document.getElementById('kanbanLightboxPdf');
  const lbZoomControls = document.getElementById('kanbanLightboxZoomControls');
  const lbTitle = document.getElementById('kanbanLightboxTitle');
  const lbMeta = document.getElementById('kanbanLightboxMeta');
  const lbOpenTab = document.getElementById('kanbanLightboxOpenTab');
  const lbDownload = document.getElementById('kanbanLightboxDownload');
  const lbShareBtn = document.getElementById('kanbanLightboxShare');
  const lbCloseBtn = document.getElementById('kanbanLightboxClose');
  const lbZoomInBtn = document.getElementById('kanbanLightboxZoomIn');
  const lbZoomOutBtn = document.getElementById('kanbanLightboxZoomOut');
  const lbZoomResetBtn = document.getElementById('kanbanLightboxZoomReset');
  const lbPrevBtn = document.getElementById('kanbanLightboxPrev');
  const lbNextBtn = document.getElementById('kanbanLightboxNext');

  let lbItems = [];
  let lbIndex = 0;
  let lbScale = 1;
  let lbPanX = 0;
  let lbPanY = 0;
  let lbDragging = false;
  let lbDragMoved = false;
  let lbStartX = 0;
  let lbStartY = 0;

  function isLightboxPdfActive() {
    return Boolean(lbPdf && !lbPdf.hidden);
  }

  function applyLightboxTransform() {
    if (!lbImg) return;
    lbImg.style.transform = `translate3d(${lbPanX}px, ${lbPanY}px, 0) scale(${lbScale})`;
    lbImg.classList.toggle('is-zoomed', lbScale > 1.01);
    if (lbZoomResetBtn && !isLightboxPdfActive()) {
      lbZoomResetBtn.textContent = `${Math.round(lbScale * 100)}%`;
    }
  }

  function resetLightboxZoom() {
    lbScale = 1;
    lbPanX = 0;
    lbPanY = 0;
    if (isLightboxPdfActive() && window.PortalPdfEmbed && typeof window.PortalPdfEmbed.resetZoom === 'function') {
      window.PortalPdfEmbed.resetZoom(lbPdf);
    }
    applyLightboxTransform();
  }

  function setLightboxZoom(nextScale) {
    if (isLightboxPdfActive() && window.PortalPdfEmbed) {
      const cur = typeof window.PortalPdfEmbed.getZoom === 'function' ? window.PortalPdfEmbed.getZoom(lbPdf) : 1;
      if (nextScale > cur && typeof window.PortalPdfEmbed.zoomIn === 'function') {
        window.PortalPdfEmbed.zoomIn(lbPdf);
      } else if (nextScale < cur && typeof window.PortalPdfEmbed.zoomOut === 'function') {
        window.PortalPdfEmbed.zoomOut(lbPdf);
      }
      return;
    }
    lbScale = Math.min(4, Math.max(0.5, Number(nextScale) || 1));
    if (lbScale <= 1.01) {
      lbPanX = 0;
      lbPanY = 0;
    }
    applyLightboxTransform();
  }

  function unmountLightboxPdf() {
    if (!lbPdf) return;
    if (window.PortalPdfEmbed && typeof window.PortalPdfEmbed.unmount === 'function') {
      window.PortalPdfEmbed.unmount(lbPdf);
    } else {
      lbPdf.innerHTML = '';
    }
    lbPdf.hidden = true;
    lbPdf.removeAttribute('data-pdf-url');
    lbPdf.removeAttribute('data-download-url');
    lbPdf.removeAttribute('aria-label');
  }

  function renderLightboxSlide() {
    const item = lbItems[lbIndex];
    if (!item || !lbImg) return;
    const isPdf = item.kind === 'pdf';
    resetLightboxZoom();
    if (lbZoomControls) lbZoomControls.hidden = false;
    if (lbZoomResetBtn) lbZoomResetBtn.textContent = '100%';
    unmountLightboxPdf();
    if (isPdf && lbPdf) {
      lbImg.hidden = true;
      lbImg.src = '';
      lbPdf.hidden = false;
      lbPdf.setAttribute('data-pdf-url', item.src || '');
      lbPdf.setAttribute('data-download-url', item.downloadUrl || item.src || '');
      lbPdf.setAttribute('aria-label', item.title || 'PDF');
      if (window.PortalPdfEmbed && typeof window.PortalPdfEmbed.mount === 'function') {
        window.PortalPdfEmbed.mount(lbPdf);
      } else {
        const frame = document.createElement('iframe');
        frame.className = 'file-viewer-pdf-frame';
        frame.src = item.src || '';
        frame.title = item.title || 'PDF';
        lbPdf.appendChild(frame);
      }
    } else {
      lbImg.hidden = false;
      lbImg.src = item.src || '';
      lbImg.alt = item.title || '';
    }
    if (lbTitle) lbTitle.textContent = item.title || '';
    if (lbMeta) {
      lbMeta.textContent = item.meta || '';
      lbMeta.hidden = !item.meta;
    }
    if (lbOpenTab) {
      lbOpenTab.href = item.openUrl || item.src || '#';
      lbOpenTab.hidden = !(item.openUrl || item.src);
      if (isPdf) {
        lbOpenTab.setAttribute('data-pdf-view', '1');
      } else {
        lbOpenTab.removeAttribute('data-pdf-view');
      }
    }
    if (lbDownload) {
      lbDownload.href = item.downloadUrl || item.src || '#';
      lbDownload.hidden = !(item.downloadUrl || item.src);
      lbDownload.setAttribute('download', item.title || '');
      if (isPdf) {
        lbDownload.setAttribute('data-pdf-download', '1');
      } else {
        lbDownload.removeAttribute('data-pdf-download');
      }
    }
    if (lbShareBtn) {
      lbShareBtn.hidden = !(item.downloadUrl || item.src);
      if (!lbShareBtn.hidden) {
        const att = (item.attachmentId && currentCardDetail)
          ? (currentCardDetail.attachments || []).find((a) => Number(a.id) === Number(item.attachmentId))
          : null;
        prepareShareFile(att || {
          filename: item.title || 'file',
          download_url: item.downloadUrl || item.src,
          url: item.downloadUrl || item.src,
          is_link: false,
        });
      }
    }
    const multi = lbItems.length > 1;
    if (lbPrevBtn) lbPrevBtn.hidden = !multi;
    if (lbNextBtn) lbNextBtn.hidden = !multi;
  }

  function onLightboxKeyDown(e) {
    if (!lbRoot || lbRoot.hidden) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      closeImageLightbox();
    } else if (e.key === 'ArrowLeft' && lbItems.length > 1) {
      e.preventDefault();
      lbIndex = (lbIndex - 1 + lbItems.length) % lbItems.length;
      renderLightboxSlide();
    } else if (e.key === 'ArrowRight' && lbItems.length > 1) {
      e.preventDefault();
      lbIndex = (lbIndex + 1) % lbItems.length;
      renderLightboxSlide();
    } else if (e.key === '+' || e.key === '=') {
      e.preventDefault();
      if (isLightboxPdfActive() && window.PortalPdfEmbed && typeof window.PortalPdfEmbed.zoomIn === 'function') {
        window.PortalPdfEmbed.zoomIn(lbPdf);
      } else {
        setLightboxZoom(lbScale + 0.25);
      }
    } else if (e.key === '-') {
      e.preventDefault();
      if (isLightboxPdfActive() && window.PortalPdfEmbed && typeof window.PortalPdfEmbed.zoomOut === 'function') {
        window.PortalPdfEmbed.zoomOut(lbPdf);
      } else {
        setLightboxZoom(lbScale - 0.25);
      }
    } else if (e.key === '0') {
      e.preventDefault();
      resetLightboxZoom();
    }
  }

  function openImageLightbox(items, startIndex = 0) {
    if (!lbRoot || !items || !items.length) return;
    lbItems = items;
    lbIndex = Math.max(0, Math.min(startIndex, items.length - 1));
    lbRoot.hidden = false;
    renderLightboxSlide();
    document.addEventListener('keydown', onLightboxKeyDown, true);
  }

  function closeImageLightbox() {
    if (!lbRoot || lbRoot.hidden) return;
    lbRoot.hidden = true;
    if (lbImg) {
      lbImg.src = '';
      lbImg.hidden = false;
    }
    unmountLightboxPdf();
    document.removeEventListener('keydown', onLightboxKeyDown, true);
  }

  if (lbRoot) {
    lbCloseBtn?.addEventListener('click', closeImageLightbox);
    lbShareBtn?.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      const item = lbItems[lbIndex];
      if (!item) return;
      const att = (item.attachmentId && currentCardDetail)
        ? (currentCardDetail.attachments || []).find((a) => Number(a.id) === Number(item.attachmentId))
        : null;
      const target = att || {
        filename: item.title || 'file',
        download_url: item.downloadUrl || item.src,
        url: item.downloadUrl || item.src,
        is_link: false,
      };
      shareAttachmentDirectly(target);
    });
    lbZoomInBtn?.addEventListener('click', () => {
      if (isLightboxPdfActive() && window.PortalPdfEmbed && typeof window.PortalPdfEmbed.zoomIn === 'function') {
        window.PortalPdfEmbed.zoomIn(lbPdf);
      } else {
        setLightboxZoom(lbScale + 0.25);
      }
    });
    lbZoomOutBtn?.addEventListener('click', () => {
      if (isLightboxPdfActive() && window.PortalPdfEmbed && typeof window.PortalPdfEmbed.zoomOut === 'function') {
        window.PortalPdfEmbed.zoomOut(lbPdf);
      } else {
        setLightboxZoom(lbScale - 0.25);
      }
    });
    lbZoomResetBtn?.addEventListener('click', resetLightboxZoom);
    lbPdf?.addEventListener('pdfembed:zoom', (ev) => {
      if (lbZoomResetBtn && ev.detail && isLightboxPdfActive()) {
        lbZoomResetBtn.textContent = `${Math.round((ev.detail.scale || 1) * 100)}%`;
      }
    });
    let lbPdfBackdropDown = false;
    lbPdf?.addEventListener('pointerdown', (e) => {
      lbPdfBackdropDown = (
        e.target === lbPdf
        || e.target.classList?.contains('pdf-embed-pages')
        || e.target.classList?.contains('pdf-embed-zoom')
      );
    });
    lbPdf?.addEventListener('click', (e) => {
      const wasBackdrop = lbPdfBackdropDown;
      lbPdfBackdropDown = false;
      if (!wasBackdrop) return;
      if (lbPdf.dataset.pdfEmbedJustDragged === '1') return;
      if (window.PortalPdfEmbed && typeof window.PortalPdfEmbed.getZoom === 'function' && window.PortalPdfEmbed.getZoom(lbPdf) > 1.01) {
        return;
      }
      if (e.target === lbPdf || e.target.classList?.contains('pdf-embed-pages') || e.target.classList?.contains('pdf-embed-zoom')) {
        closeImageLightbox();
      }
    });
    lbPrevBtn?.addEventListener('click', (e) => {
      e.stopPropagation();
      if (lbItems.length < 2) return;
      lbIndex = (lbIndex - 1 + lbItems.length) % lbItems.length;
      renderLightboxSlide();
    });
    lbNextBtn?.addEventListener('click', (e) => {
      e.stopPropagation();
      if (lbItems.length < 2) return;
      lbIndex = (lbIndex + 1) % lbItems.length;
      renderLightboxSlide();
    });

    lbStage?.addEventListener('click', (e) => {
      if (lbDragMoved) {
        lbDragMoved = false;
        return;
      }
      if (e.target === lbStage) {
        closeImageLightbox();
      }
    });

    lbStage?.addEventListener('wheel', (e) => {
      if (lbPdf && !lbPdf.hidden) return;
      e.preventDefault();
      const delta = e.deltaY < 0 ? 0.2 : -0.2;
      setLightboxZoom(lbScale + delta);
    }, { passive: false });

    lbImg?.addEventListener('dblclick', (e) => {
      e.stopPropagation();
      if (lbScale > 1.05) {
        resetLightboxZoom();
      } else {
        setLightboxZoom(2);
      }
    });

    lbImg?.addEventListener('pointerdown', (e) => {
      if (lbScale <= 1.01) return;
      lbDragging = true;
      lbDragMoved = false;
      lbStartX = e.clientX - lbPanX;
      lbStartY = e.clientY - lbPanY;
      lbImg.classList.add('is-dragging');
      lbImg.setPointerCapture?.(e.pointerId);
    });

    lbImg?.addEventListener('pointermove', (e) => {
      if (!lbDragging) return;
      lbDragMoved = true;
      lbPanX = e.clientX - lbStartX;
      lbPanY = e.clientY - lbStartY;
      applyLightboxTransform();
    });

    const stopDrag = () => {
      if (!lbDragging) return;
      lbDragging = false;
      lbImg?.classList.remove('is-dragging');
    };
    lbImg?.addEventListener('pointerup', stopDrag);
    lbImg?.addEventListener('pointercancel', stopDrag);
  }

  document.getElementById('cardModalCover')?.addEventListener('click', (e) => {
    const img = e.target.closest('img');
    if (!img || !currentCardDetail || !currentCardDetail.cover) return;
    const attachments = (currentCardDetail.attachments || [])
      .filter((a) => a && a.is_image && (a.preview_url || a.url) && a.portal_file_access !== false);
    const items = attachments.map((a) => ({
      id: a.id,
      attachmentId: a.id,
      src: a.preview_url || a.url,
      title: a.filename || '',
      meta: a.created_at ? formatAddedAt(a.created_at) : '',
      openUrl: a.is_link ? a.url : (a.preview_url || a.url),
      downloadUrl: a.url || a.preview_url,
    }));
    const coverId = currentCardDetail.cover_attachment_id || currentCardDetail.cover.id;
    const idx = items.findIndex((x) => Number(x.id) === Number(coverId));
    if (idx >= 0) {
      openImageLightbox(items, idx);
    } else {
      const c = currentCardDetail.cover;
      openImageLightbox([{
        id: c.id,
        attachmentId: c.id,
        src: c.preview_url || c.url,
        title: c.filename || '',
        meta: c.created_at ? formatAddedAt(c.created_at) : '',
        openUrl: c.is_link ? c.url : (c.preview_url || c.url),
        downloadUrl: c.url || c.preview_url,
      }], 0);
    }
  });

  document.getElementById('cardModalDescriptionView')?.addEventListener('click', (e) => {
    const img = e.target.closest('img');
    if (!img) return;
    e.preventDefault();
    e.stopPropagation();
    const src = img.getAttribute('src') || '';
    if (!src) return;
    const title = img.getAttribute('alt') || src.split('/').pop()?.split('?')[0] || '';
    openImageLightbox([{ src, title, openUrl: src, downloadUrl: src }], 0);
  });

  // ── Custom right-click context menu (Desktop) ────────────────────────────
  if (window.PrismateamsContextMenu && window.PrismateamsContextMenu.isEnabled()) {
    const canTransfer = !isShare && Boolean(document.getElementById('kanbanBoardCopyBtn') || document.getElementById('cardCopyBtn'));

    // 1. Card context menu
    window.PrismateamsContextMenu.registerMatcher(
      (target) => target.closest('.kanban-card[data-card-id]'),
      (_e, cardEl) => {
        const cardId = Number(cardEl.getAttribute('data-card-id'));
        const card = findCard(cardId);
        if (!card) return null;
        const actions = [
          {
            label: esc(i18n.view || 'Öffnen'),
            icon: 'bi-box-arrow-up-right',
            onClick: () => openCard(card.id),
          },
        ];
        if (canEdit) {
          actions.push({
            label: esc(card.completed ? (i18n.uncomplete || 'Erledigt aufheben') : (i18n.complete || 'Als erledigt markieren')),
            icon: card.completed ? 'bi-circle' : 'bi-check-circle',
            onClick: async () => {
              try {
                const r = await api(`/kanban/api/cards/${card.id}`, {
                  method: 'PATCH',
                  body: { completed: !card.completed },
                });
                if (r && r.card) {
                  upsertCardLocal(r.card);
                  renderBoard();
                }
              } catch (err) {
                notify(err.message || 'Fehler', 'danger');
              }
            },
          });
        }
        if (canEdit && canTransfer) {
          if (card.is_template) {
            actions.push({
              label: esc(i18n.createFromTemplate || 'Karte aus Vorlage erstellen'),
              icon: 'bi-box-arrow-up-right',
              onClick: () => openTransferModal({ kind: 'card', action: 'copy', id: card.id, fromTemplate: true }),
            });
          }
          actions.push({
            label: esc(i18n.copyCard || 'Karte kopieren'),
            icon: 'bi-copy',
            onClick: () => openTransferModal({ kind: 'card', action: 'copy', id: card.id }),
          });
          actions.push({
            label: esc(i18n.moveCard || 'Karte verschieben'),
            icon: 'bi-arrow-right-circle',
            onClick: () => openTransferModal({ kind: 'card', action: 'move', id: card.id }),
          });
          actions.push({
            label: esc(card.is_template ? (i18n.cardTemplateUnmark || 'Vorlage aufheben') : (i18n.cardTemplateMark || 'Als Vorlage markieren')),
            icon: 'bi-card-heading',
            onClick: async () => {
              try {
                const r = await api(`/kanban/api/cards/${card.id}`, {
                  method: 'PATCH',
                  body: { is_template: !card.is_template },
                });
                if (r && r.card) {
                  upsertCardLocal(r.card);
                  renderBoard();
                }
              } catch (err) {
                notify(err.message || 'Fehler', 'danger');
              }
            },
          });
        }
        if (canEdit) {
          actions.push({ divider: true });
          actions.push({
            label: esc(i18n.delete || 'Löschen'),
            icon: 'bi-trash',
            danger: true,
            onClick: async () => {
              if (!(await askConfirm(i18n.deleteCardConfirm || 'Karte löschen?'))) return;
              try {
                await api(`/kanban/api/cards/${card.id}`, { method: 'DELETE' });
                for (const l of board.lists || []) {
                  l.cards = (l.cards || []).filter((c) => c.id !== card.id);
                }
                renderBoard();
              } catch (err) {
                notify(err.message || 'Fehler', 'danger');
              }
            },
          });
        }
        return actions;
      }
    );

    // 2. List context menu
    window.PrismateamsContextMenu.registerMatcher(
      (target) => {
        if (target.closest('.kanban-card[data-card-id]')) return null;
        return target.closest('.kanban-list-col[data-list-id]');
      },
      (_e, listEl) => {
        if (!canEdit) return null;
        const listId = Number(listEl.getAttribute('data-list-id'));
        const list = findList(listId);
        if (!list) return null;
        const listIdx = (board.lists || []).findIndex((l) => l.id === listId);
        const actions = [
          {
            label: esc(i18n.addCard || 'Karte hinzufügen'),
            icon: 'bi-plus-lg',
            onClick: () => {
              if (listEl.classList.contains('is-collapsed')) {
                listEl.classList.remove('is-collapsed');
                collapsedListIds.delete(listId);
                setCollapsedListIds(collapsedListIds);
              }
              listEl.querySelector(`.kanban-add-card-btn[data-list-id="${listId}"]`)?.click();
            },
          },
          {
            label: esc(i18n.rename || 'Umbenennen'),
            icon: 'bi-pencil',
            onClick: () => listEl.querySelector(`[data-list-rename="${listId}"]`)?.click(),
          },
          {
            label: esc(i18n.listDefaultFields || 'Standard-Felder'),
            icon: 'bi-ui-checks-grid',
            onClick: () => openListDefaultFieldsModal(listId),
          },
        ];
        if (canTransfer) {
          actions.push({
            label: esc(i18n.copyList || 'Liste kopieren…'),
            icon: 'bi-copy',
            onClick: () => openTransferModal({ kind: 'list', action: 'copy', id: listId }),
          });
          actions.push({
            label: esc(i18n.moveList || 'Liste verschieben…'),
            icon: 'bi-arrow-right-circle',
            onClick: () => openTransferModal({ kind: 'list', action: 'move', id: listId }),
          });
        }
        if (listIdx > 0) {
          actions.push({
            label: esc(i18n.moveListLeft || 'Nach links verschieben'),
            icon: 'bi-arrow-left',
            onClick: () => moveListByOffset(listId, -1),
          });
        }
        if (listIdx >= 0 && listIdx < (board.lists || []).length - 1) {
          actions.push({
            label: esc(i18n.moveListRight || 'Nach rechts verschieben'),
            icon: 'bi-arrow-right',
            onClick: () => moveListByOffset(listId, 1),
          });
        }
        actions.push({ divider: true });
        actions.push({
          label: esc(i18n.delete || 'Löschen'),
          icon: 'bi-trash',
          danger: true,
          onClick: () => listEl.querySelector(`[data-list-delete="${listId}"]`)?.click(),
        });
        return actions;
      }
    );

    // 3. Empty board canvas context menu
    window.PrismateamsContextMenu.registerMatcher(
      (target) => {
        if (target.closest('.kanban-card[data-card-id], .kanban-list-col[data-list-id], .kanban-add-list-wrap')) return null;
        return target.closest('#kanbanLists');
      },
      () => {
        const actions = [];
        if (canEdit) {
          actions.push({
            label: esc(i18n.addList || 'Liste hinzufügen'),
            icon: 'bi-plus-lg',
            onClick: () => document.getElementById('kanbanShowAddList')?.click(),
          });
        }
        const filterBtn = document.getElementById('kanbanFilterBtn');
        if (filterBtn) {
          actions.push({
            label: esc(i18n.filter || 'Filtern'),
            icon: 'bi-funnel',
            onClick: () => filterBtn.click(),
          });
        }
        if (canTransfer) {
          actions.push({
            label: esc(i18n.copyBoard || 'Board kopieren'),
            icon: 'bi-copy',
            onClick: () => openTransferModal({ kind: 'board', action: 'copy', id: boardId }),
          });
        }
        return actions.length ? actions : null;
      }
    );
  }

  window.InventoryPillSelect?.enhanceMarked();
  if (shareScope === 'board') {
    renderBoardMembers();
    refreshNotificationsBadge();
  }
  renderBoard();
  if (shareScope === 'card' && board.shared_card) {
    openCard(board.shared_card.id, board.shared_card);
  }
  connectSSE();
})();
