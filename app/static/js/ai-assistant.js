/* AI Assistant drawer — session-scoped history and signed action confirmation */
(function () {
    'use strict';

    const panel = document.getElementById('aiAssistantPanel');
    const desktopBtn = document.getElementById('aiAssistantToggleBtn');
    const mobileBtn = document.getElementById('aiAssistantMobileToggleBtn');
    const toggleBtns = [desktopBtn, mobileBtn].filter(Boolean);
    if (!panel || !toggleBtns.length) return;

    const closeBtn = document.getElementById('aiAssistantCloseBtn');
    const clearBtn = document.getElementById('aiAssistantClearBtn');
    const messagesEl = document.getElementById('aiAssistantMessages');
    const form = document.getElementById('aiAssistantForm');
    const input = document.getElementById('aiAssistantInput');
    const sendBtn = document.getElementById('aiAssistantSendBtn');

    const chatUrl = panel.dataset.chatUrl;
    const confirmUrl = panel.dataset.confirmUrl;
    const userId = panel.dataset.userId || 'anon';
    const storageKey = `pt_ai_history_${userId}`;

    let history = [];
    let busy = false;
    let attachBrowserLog = false;
    const browserLogs = [];

    function pushBrowserLog(entry) {
        browserLogs.push(`[${new Date().toISOString().slice(11, 19)}] ${String(entry || '').slice(0, 300)}`);
        if (browserLogs.length > 25) browserLogs.shift();
    }

    const origConsoleError = console.error;
    console.error = function () {
        try {
            pushBrowserLog('console.error: ' + Array.from(arguments).map(String).join(' '));
        } catch (_e) {}
        return origConsoleError.apply(console, arguments);
    };
    window.addEventListener('error', (ev) => {
        pushBrowserLog(`error: ${ev.message || 'unknown'} (${ev.filename || ''}:${ev.lineno || 0})`);
    });
    window.addEventListener('unhandledrejection', (ev) => {
        pushBrowserLog(`unhandledrejection: ${ev.reason || 'unknown'}`);
    });

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute('content') || '' : '';
    }

    function loadHistory() {
        try {
            const raw = sessionStorage.getItem(storageKey);
            const parsed = raw ? JSON.parse(raw) : [];
            history = Array.isArray(parsed) ? parsed : [];
        } catch (_e) {
            history = [];
        }
    }

    function saveHistory() {
        try {
            sessionStorage.setItem(storageKey, JSON.stringify(history.slice(-24)));
        } catch (_e) {
            // ignore storage quota errors
        }
    }

    function createPillLink(label, rawHref) {
        let href = String(rawHref || '').trim();
        if (href.startsWith(window.location.origin + '/')) {
            href = href.slice(window.location.origin.length);
        }
        if (!href.startsWith('/')) {
            return document.createTextNode(label);
        }
        const a = document.createElement('a');
        a.href = href;
        a.className = 'btn btn-sm mod-pill-btn ai-assistant-link-btn';
        const span = document.createElement('span');
        span.textContent = label;
        const icon = document.createElement('i');
        icon.className = 'bi bi-arrow-up-right';
        icon.setAttribute('aria-hidden', 'true');
        a.appendChild(span);
        a.appendChild(icon);
        return a;
    }

    function appendInlineMarkdown(container, text) {
        const tokenRe = /(\[([^\]]+)\]\(([^)\s]+)\)|\*\*([^*]+)\*\*|`([^`]+)`)/g;
        let lastIndex = 0;
        let match;
        while ((match = tokenRe.exec(text)) !== null) {
            if (match.index > lastIndex) {
                container.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
            }
            if (match[2] && match[3]) {
                container.appendChild(createPillLink(match[2], match[3]));
            } else if (match[4]) {
                const strong = document.createElement('strong');
                strong.textContent = match[4];
                container.appendChild(strong);
            } else if (match[5]) {
                const code = document.createElement('code');
                code.className = 'ai-assistant-code';
                code.textContent = match[5];
                container.appendChild(code);
            }
            lastIndex = tokenRe.lastIndex;
        }
        if (lastIndex < text.length) {
            container.appendChild(document.createTextNode(text.slice(lastIndex)));
        }
    }

    function appendFormattedText(container, text) {
        const lines = String(text || '').split(/\r?\n/);
        let currentList = null;
        let listTag = null;

        function flushList() {
            if (currentList) {
                container.appendChild(currentList);
                currentList = null;
                listTag = null;
            }
        }

        lines.forEach((rawLine) => {
            const line = rawLine.trimEnd();
            const trimmed = line.trim();
            if (!trimmed) {
                flushList();
                return;
            }
            const headingMatch = /^#{1,3}\s+(.+)$/.exec(trimmed);
            if (headingMatch) {
                flushList();
                const h = document.createElement('div');
                h.className = 'fw-semibold mt-1 mb-1';
                appendInlineMarkdown(h, headingMatch[1]);
                container.appendChild(h);
                return;
            }
            const ulMatch = /^[-*]\s+(.+)$/.exec(trimmed);
            if (ulMatch) {
                if (listTag !== 'ul') {
                    flushList();
                    currentList = document.createElement('ul');
                    currentList.className = 'ai-assistant-list';
                    listTag = 'ul';
                }
                const li = document.createElement('li');
                appendInlineMarkdown(li, ulMatch[1]);
                currentList.appendChild(li);
                return;
            }
            const olMatch = /^\d+\.\s+(.+)$/.exec(trimmed);
            if (olMatch) {
                if (listTag !== 'ol') {
                    flushList();
                    currentList = document.createElement('ol');
                    currentList.className = 'ai-assistant-list';
                    listTag = 'ol';
                }
                const li = document.createElement('li');
                appendInlineMarkdown(li, olMatch[1]);
                currentList.appendChild(li);
                return;
            }
            flushList();
            const p = document.createElement('div');
            p.className = 'ai-assistant-para';
            appendInlineMarkdown(p, trimmed);
            container.appendChild(p);
        });
        flushList();
    }

    function renderEmptySuggestions() {
        const empty = document.createElement('div');
        empty.className = 'ai-assistant-empty';

        const intro = document.createElement('div');
        intro.textContent = panel.dataset.i18nEmpty || '';
        empty.appendChild(intro);

        const wrap = document.createElement('div');
        wrap.className = 'ai-assistant-suggestions';

        const items = [
            {
                icon: 'bi-question-circle',
                label: panel.dataset.i18nSugModule || 'Frage zu einem Modul',
                prefill: panel.dataset.i18nSugModulePrefill || 'Wie funktioniert im Portal ',
            },
            {
                icon: 'bi-lightning',
                label: panel.dataset.i18nSugTask || 'Aufgabe anlegen',
                prefill: panel.dataset.i18nSugTaskPrefill || 'Erstelle für mich ',
            },
            {
                icon: 'bi-search',
                label: panel.dataset.i18nSugSearch || 'Im Portal suchen',
                prefill: panel.dataset.i18nSugSearchPrefill || 'Suche im Portal nach ',
            },
        ];
        if (panel.dataset.feedbackAvailable === '1') {
            items.unshift({
                icon: 'bi-bug',
                label: panel.dataset.i18nReportBtn || 'Problem melden',
                onClick: () => askReportPageContext(),
            });
        }

        items.forEach((cfg) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'ai-assistant-suggestion-chip';
            const ic = document.createElement('i');
            ic.className = `bi ${cfg.icon}`;
            ic.setAttribute('aria-hidden', 'true');
            const sp = document.createElement('span');
            sp.textContent = cfg.label;
            btn.appendChild(ic);
            btn.appendChild(sp);
            btn.addEventListener('click', () => {
                if (cfg.onClick) {
                    cfg.onClick();
                } else if (cfg.sendDirect) {
                    sendMessage(cfg.sendDirect);
                } else {
                    input.value = cfg.prefill || '';
                    input.focus();
                }
            });
            wrap.appendChild(btn);
        });

        empty.appendChild(wrap);
        messagesEl.appendChild(empty);
    }

    function askReportPageContext() {
        messagesEl.innerHTML = '';
        const q = document.createElement('div');
        q.className = 'ai-assistant-msg ai-assistant-msg--assistant';
        q.textContent = `${panel.dataset.i18nReportAskPage || 'Hängt das Problem mit der aktuellen Seite zusammen?'} (${window.location.pathname})`;
        messagesEl.appendChild(q);

        const wrap = document.createElement('div');
        wrap.className = 'ai-assistant-suggestions';

        const yesBtn = document.createElement('button');
        yesBtn.type = 'button';
        yesBtn.className = 'ai-assistant-suggestion-chip';
        yesBtn.textContent = panel.dataset.i18nReportYesPage || 'Ja, aktuelle Seite (+ Browser-Log)';
        yesBtn.addEventListener('click', () => {
            attachBrowserLog = true;
            const tmpl = panel.dataset.i18nReportWithPage || 'Problem auf der aktuellen Seite ({page}).';
            sendMessage(tmpl.replace('{page}', window.location.pathname));
        });

        const noBtn = document.createElement('button');
        noBtn.type = 'button';
        noBtn.className = 'ai-assistant-suggestion-chip';
        noBtn.textContent = panel.dataset.i18nReportNoPage || 'Nein, anderes Modul';
        noBtn.addEventListener('click', () => {
            attachBrowserLog = false;
            sendMessage(panel.dataset.i18nReportOtherPage || 'Problem in einem anderen Bereich.');
        });

        wrap.appendChild(yesBtn);
        wrap.appendChild(noBtn);
        messagesEl.appendChild(wrap);
    }

    function renderHistory() {
        messagesEl.innerHTML = '';
        if (!history.length) {
            renderEmptySuggestions();
            return;
        }
        history.forEach((item) => {
            if (item.kind === 'action') {
                messagesEl.appendChild(buildActionCard(item));
            } else {
                const div = document.createElement('div');
                div.className = `ai-assistant-msg ai-assistant-msg--${item.role === 'user' ? 'user' : 'assistant'}`;
                appendFormattedText(div, item.content || '');
                if (item.url) {
                    const br = document.createElement('div');
                    br.className = 'mt-2';
                    br.appendChild(createPillLink(panel.dataset.i18nOpen || 'Open', item.url));
                    div.appendChild(br);
                }
                messagesEl.appendChild(div);
            }
        });
        const pendingItems = history.filter((i) => i.kind === 'action' && i.status === 'pending');
        if (pendingItems.length > 1) {
            const batchBar = document.createElement('div');
            batchBar.className = 'd-flex justify-content-end';
            const allBtn = document.createElement('button');
            allBtn.type = 'button';
            allBtn.className = 'btn btn-sm btn-accent mod-pill-btn';
            allBtn.textContent = `${panel.dataset.i18nConfirmAll || 'Confirm all'} (${pendingItems.length})`;
            allBtn.addEventListener('click', async () => {
                allBtn.disabled = true;
                for (const act of pendingItems) {
                    await executeActionRequest(act);
                }
                saveHistory();
                renderHistory();
            });
            batchBar.appendChild(allBtn);
            messagesEl.appendChild(batchBar);
        }
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function buildActionCard(actionItem) {
        const card = document.createElement('div');
        card.className = 'ai-assistant-action-card';

        const chain = document.createElement('div');
        chain.className = 'ai-assistant-action-chain';
        chain.textContent = actionItem.action_chain || '';
        card.appendChild(chain);

        if (actionItem.risk_level === 'warning' && actionItem.risk_text) {
            const risk = document.createElement('div');
            risk.className = 'ai-assistant-action-risk';
            const icon = document.createElement('i');
            icon.className = 'bi bi-exclamation-triangle';
            icon.setAttribute('aria-hidden', 'true');
            const txt = document.createElement('span');
            txt.textContent = actionItem.risk_text;
            risk.appendChild(icon);
            risk.appendChild(txt);
            card.appendChild(risk);
        }

        if (actionItem.status === 'pending') {
            const btns = document.createElement('div');
            btns.className = 'ai-assistant-action-buttons';

            const confirmBtn = document.createElement('button');
            confirmBtn.type = 'button';
            confirmBtn.className = 'btn btn-sm btn-accent mod-pill-btn';
            confirmBtn.textContent = panel.dataset.i18nConfirm || 'Confirm';
            confirmBtn.addEventListener('click', () => executeAction(actionItem, confirmBtn, cancelBtn));

            const cancelBtn = document.createElement('button');
            cancelBtn.type = 'button';
            cancelBtn.className = 'btn btn-sm btn-outline-secondary mod-pill-btn';
            cancelBtn.textContent = panel.dataset.i18nCancel || 'Cancel';
            cancelBtn.addEventListener('click', () => {
                actionItem.status = 'cancelled';
                actionItem.resultText = panel.dataset.i18nCancelled || 'Cancelled';
                saveHistory();
                renderHistory();
            });

            btns.appendChild(confirmBtn);
            btns.appendChild(cancelBtn);
            card.appendChild(btns);
        } else {
            const status = document.createElement('div');
            status.className = 'small text-body-secondary';
            status.textContent = actionItem.resultText || '';
            card.appendChild(status);
            if (actionItem.resultUrl) {
                const wrap = document.createElement('div');
                wrap.className = 'mt-1';
                wrap.appendChild(createPillLink(panel.dataset.i18nOpen || 'Open', actionItem.resultUrl));
                card.appendChild(wrap);
            }
        }
        return card;
    }

    async function executeActionRequest(actionItem) {
        try {
            const res = await fetch(confirmUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({ token: actionItem.token }),
            });
            const data = await res.json();
            if (res.ok && data.ok) {
                actionItem.status = 'done';
                actionItem.resultText = data.message || '';
                actionItem.resultUrl = data.url || '';
                return data.followup_token || '';
            } else {
                actionItem.status = 'error';
                actionItem.resultText = data.error || panel.dataset.i18nError || 'Error';
            }
        } catch (_e) {
            actionItem.status = 'error';
            actionItem.resultText = panel.dataset.i18nError || 'Error';
        }
        return '';
    }

    async function executeAction(actionItem, confirmBtn, cancelBtn) {
        confirmBtn.disabled = true;
        cancelBtn.disabled = true;
        const followupToken = await executeActionRequest(actionItem);
        saveHistory();
        renderHistory();
        if (followupToken && !busy) {
            await requestChatTurn({ confirmed_tool_token: followupToken });
        }
    }

    async function requestChatTurn(extraPayload) {
        busy = true;
        sendBtn.disabled = true;

        const thinkingEl = document.createElement('div');
        thinkingEl.className = 'ai-assistant-msg ai-assistant-msg--assistant text-body-secondary';
        thinkingEl.textContent = panel.dataset.i18nThinking || '...';
        messagesEl.appendChild(thinkingEl);
        messagesEl.scrollTop = messagesEl.scrollHeight;

        const apiMessages = history
            .filter((item) => item.kind === 'msg')
            .slice(-12)
            .map((item) => ({ role: item.role, content: item.content, sig: item.sig || '' }));

        try {
            const res = await fetch(chatUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify(Object.assign({
                    messages: apiMessages,
                    page_url: window.location.pathname + window.location.search,
                    browser_log: attachBrowserLog ? browserLogs.join('\n') : '',
                }, extraPayload || {})),
            });
            const data = await res.json();
            if (res.ok) {
                if (data.reply) {
                    history.push({ kind: 'msg', role: 'assistant', content: data.reply, sig: data.reply_sig || '' });
                }
                if (Array.isArray(data.pending_actions)) {
                    data.pending_actions.forEach((act) => {
                        history.push({
                            kind: 'action',
                            status: 'pending',
                            token: act.token,
                            module: act.module,
                            action_chain: act.action_chain,
                            risk_level: act.risk_level,
                            risk_text: act.risk_text,
                        });
                    });
                }
            } else {
                history.push({
                    kind: 'msg',
                    role: 'assistant',
                    content: data.error || panel.dataset.i18nError || 'Error',
                });
            }
        } catch (_e) {
            history.push({
                kind: 'msg',
                role: 'assistant',
                content: panel.dataset.i18nError || 'Error',
            });
        } finally {
            busy = false;
            sendBtn.disabled = false;
            saveHistory();
            renderHistory();
        }
    }

    async function sendMessage(text) {
        const clean = (text || '').trim();
        if (!clean || busy) return;

        history.push({ kind: 'msg', role: 'user', content: clean });
        saveHistory();
        renderHistory();
        await requestChatTurn({});
    }

    function setOpen(open) {
        panel.classList.toggle('d-none', !open);
        toggleBtns.forEach((btn) => btn.setAttribute('aria-expanded', open ? 'true' : 'false'));
        if (open) {
            loadHistory();
            renderHistory();
            input.focus();
        }
    }

    toggleBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
            const isHidden = panel.classList.contains('d-none');
            setOpen(isHidden);
        });
    });

    if (closeBtn) {
        closeBtn.addEventListener('click', () => setOpen(false));
    }

    if (clearBtn) {
        clearBtn.addEventListener('click', () => {
            history = [];
            attachBrowserLog = false;
            saveHistory();
            renderHistory();
        });
    }

    form.addEventListener('submit', (e) => {
        e.preventDefault();
        const val = input.value;
        input.value = '';
        input.style.height = '';
        sendMessage(val);
    });

    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            form.dispatchEvent(new Event('submit', { cancelable: true }));
        }
    });

    input.addEventListener('input', () => {
        input.style.height = 'auto';
        input.style.height = Math.min(input.scrollHeight, 112) + 'px';
    });

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !panel.classList.contains('d-none')) {
            setOpen(false);
        }
    });
})();
