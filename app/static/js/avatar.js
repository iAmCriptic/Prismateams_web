/**
 * Canonical Avatar Helper (mirrors app/utils/avatar.py).
 * 1. No photo? Two initials on a color picked from a hash of the name.
 * 2. Circles for people, rounded squares for teams.
 * 3. Stacks overlap ~30% with a 2px ring. After 4 faces, show +N.
 * 4. Status dot: quarter of the avatar, bottom right, same 2px ring.
 * 5. Fixed sizes: 24, 32, 40, 64 px. Initials at 40% of the diameter.
 */
(function (global) {
    'use strict';

    var SIZES = [24, 32, 40, 64];
    var PALETTE = [
        '#2563eb', // blue
        '#4f46e5', // indigo
        '#7c3aed', // violet
        '#9333ea', // purple
        '#c026d3', // fuchsia
        '#db2777', // pink
        '#dc2626', // red
        '#d97706', // amber-dark
        '#059669', // emerald
        '#0d9488', // teal
        '#0284c7', // sky-dark
        '#475569'  // slate
    ];

    function esc(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function normalizeSize(size, fallback) {
        var def = typeof fallback === 'number' ? fallback : 40;
        var num = parseInt(size, 10);
        if (isNaN(num)) return def;
        if (SIZES.indexOf(num) !== -1) return num;
        var best = SIZES[0];
        var bestDiff = Math.abs(best - num);
        for (var i = 1; i < SIZES.length; i++) {
            var diff = Math.abs(SIZES[i] - num);
            if (diff < bestDiff) {
                best = SIZES[i];
                bestDiff = diff;
            }
        }
        return best;
    }

    function cleanName(name) {
        var text = String(name == null ? '' : name).trim();
        while (text.length >= 2 && (text[0] === '"' || text[0] === "'") && text[text.length - 1] === text[0]) {
            text = text.slice(1, -1).trim();
        }
        var stripped = text.replace(/\s*\([^)]*\)\s*$/, '').trim();
        return stripped || text;
    }

    function hasAlnum(str) {
        return /[0-9A-Za-zÀ-ÖØ-öø-ÿĀ-žА-Яа-яЁё]/.test(str);
    }

    function firstAlnum(str) {
        var m = String(str).match(/[0-9A-Za-zÀ-ÖØ-öø-ÿĀ-žА-Яа-яЁё]/);
        return m ? m[0] : (str[0] || '');
    }

    function allAlnum(str) {
        var m = String(str).match(/[0-9A-Za-zÀ-ÖØ-öø-ÿĀ-žА-Яа-яЁё]/g);
        return m ? m.join('') : '';
    }

    function initials(name) {
        var cleaned = cleanName(name);
        if (!cleaned) return '??';
        if (cleaned.indexOf('@') !== -1 && cleaned.indexOf(' ') === -1) {
            cleaned = cleaned.split('@')[0];
        }
        var tokens = cleaned.split(/\s+/).filter(hasAlnum);
        if (tokens.length >= 2) {
            return (firstAlnum(tokens[0]) + firstAlnum(tokens[tokens.length - 1])).toUpperCase();
        }
        if (tokens.length === 1) {
            var sub = tokens[0].split(/[-_.]+/).filter(hasAlnum);
            if (sub.length >= 2) {
                return (firstAlnum(sub[0]) + firstAlnum(sub[sub.length - 1])).toUpperCase();
            }
            var alnum = allAlnum(tokens[0]);
            if (alnum.length >= 2) return alnum.slice(0, 2).toUpperCase();
            if (alnum.length === 1) return alnum[0].toUpperCase();
            return tokens[0].slice(0, 2).toUpperCase();
        }
        return '??';
    }

    function color(name) {
        var key = cleanName(name).toLowerCase();
        if (!key) return PALETTE[0];
        var h = 2166136261;
        for (var i = 0; i < key.length; i++) {
            h ^= key.charCodeAt(i);
            h = Math.imul(h, 16777619) >>> 0;
        }
        return PALETTE[h % PALETTE.length];
    }

    function renderHtml(opts) {
        var o = opts || {};
        var name = o.name || '';
        var imageUrl = (o.imageUrl || '').trim();
        var isTeam = Boolean(o.isTeam);
        var size = normalizeSize(o.size, 40);
        var status = o.status ? String(o.status).trim().toLowerCase() : '';
        var ringBg = o.ringBg ? String(o.ringBg).trim() : '';
        var extraClass = o.extraClass ? ' ' + String(o.extraClass).trim() : '';
        var title = o.title != null ? String(o.title) : name;
        var alt = o.alt != null ? String(o.alt) : name;

        var init = o.initials || initials(name);
        var bg = o.color || color(name);

        var classes = ['pt-avatar', 'pt-avatar--' + size];
        if (isTeam) classes.push('pt-avatar--team');
        if (extraClass && !status) classes.push(extraClass.trim());

        var styleParts = [];
        if (!imageUrl) {
            styleParts.push('background-color:' + bg);
        }
        if (ringBg && !status) {
            styleParts.push('--pt-avatar-ring:' + ringBg);
        }

        var inner;
        if (imageUrl) {
            inner =
                '<img src="' + esc(imageUrl) + '" alt="' + esc(alt) + '" ' +
                'data-pt-initials="' + esc(init) + '" data-pt-color="' + esc(bg) + '" ' +
                'onerror="var p=this.parentElement;if(p){p.style.backgroundColor=this.dataset.ptColor||\'\';p.textContent=this.dataset.ptInitials||\'??\';}">';
        } else {
            inner = esc(init);
        }

        var titleAttr = title ? ' title="' + esc(title) + '"' : '';
        var styleAttr = styleParts.length ? ' style="' + esc(styleParts.join(';')) + '"' : '';
        var avatarEl = '<span class="' + classes.join(' ') + '"' + styleAttr + (status ? '' : titleAttr) + '>' + inner + '</span>';

        if (!status) {
            return avatarEl;
        }

        var wrapClasses = ['pt-avatar-wrap', 'pt-avatar--' + size];
        if (extraClass) wrapClasses.push(extraClass.trim());
        var wrapStyle = ringBg ? ' style="--pt-avatar-ring:' + esc(ringBg) + '"' : '';
        return (
            '<span class="' + wrapClasses.join(' ') + '"' + wrapStyle + titleAttr + '>' +
            avatarEl +
            '<span class="pt-avatar-status pt-avatar-status--' + esc(status) + '" aria-hidden="true"></span>' +
            '</span>'
        );
    }

    function renderStackHtml(items, opts) {
        var list = Array.isArray(items) ? items : [];
        var o = opts || {};
        var size = normalizeSize(o.size, 32);
        var maxVisible = typeof o.maxVisible === 'number' ? o.maxVisible : 4;
        var isTeam = Boolean(o.isTeam);
        var ringBg = o.ringBg ? String(o.ringBg).trim() : '';
        var extraClass = o.extraClass ? ' ' + String(o.extraClass).trim() : '';

        var visible = list.slice(0, maxVisible);
        var overflow = list.length - visible.length;

        var parts = visible.map(function (item) {
            return renderHtml({
                name: item && item.name,
                initials: item && item.initials,
                imageUrl: item && (item.imageUrl || item.avatar_url || item.profile_picture_url),
                isTeam: item && item.isTeam != null ? item.isTeam : isTeam,
                size: size,
                status: item && item.status,
                ringBg: ringBg
            });
        });

        if (overflow > 0) {
            var moreClasses = ['pt-avatar', 'pt-avatar--' + size, 'pt-avatar--more'];
            if (isTeam) moreClasses.push('pt-avatar--team');
            parts.push('<span class="' + moreClasses.join(' ') + '" title="+' + overflow + '">+' + overflow + '</span>');
        }

        var stackStyle = ringBg ? ' style="--pt-avatar-ring:' + esc(ringBg) + '"' : '';
        return '<div class="pt-avatar-stack' + esc(extraClass) + '"' + stackStyle + '>' + parts.join('') + '</div>';
    }

    global.PrismateamsAvatar = {
        SIZES: SIZES,
        PALETTE: PALETTE,
        normalizeSize: normalizeSize,
        initials: initials,
        color: color,
        renderHtml: renderHtml,
        renderStackHtml: renderStackHtml
    };
})(window);
