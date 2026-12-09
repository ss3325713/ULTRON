/* Shared Pure UI, Date, Sanitization & Confirmation Helpers for Study Space */

export function escapeHtml(str) {
    return String(str ?? '').replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
    }[ch]));
}

export function todayYmd() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

export function addDaysYmd(ymdStr, offsetDays) {
    const base = ymdStr ? new Date(`${ymdStr}T12:00:00`) : new Date();
    base.setDate(base.getDate() + offsetDays);
    const y = base.getFullYear();
    const m = String(base.getMonth() + 1).padStart(2, '0');
    const day = String(base.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

export function formatShortDate(ymdOrEpoch) {
    if (!ymdOrEpoch) return '—';
    let dt;
    if (typeof ymdOrEpoch === 'number') {
        dt = new Date(ymdOrEpoch * 1000);
    } else {
        const s = String(ymdOrEpoch);
        dt = s.length === 10 ? new Date(`${s}T12:00:00`) : new Date(s);
    }
    if (Number.isNaN(dt.getTime())) return String(ymdOrEpoch);
    return dt.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function formatDateTimeCompact(epochSec) {
    if (!epochSec) return '—';
    const dt = new Date(Number(epochSec) * 1000);
    if (Number.isNaN(dt.getTime())) return '—';
    return dt.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

export function priorityInfo(p) {
    const n = Number(p) || 2;
    if (n === 1) return { label: 'High (P1)', cls: 'badge-crimson' };
    if (n === 3) return { label: 'Low (P3)', cls: 'badge-dim' };
    return { label: 'Medium (P2)', cls: 'badge-amber' };
}

export function renderEmptyState(iconClass, title, subtitle) {
    return `
        <div class="study-empty-state">
            <i class="${escapeHtml(iconClass)}" aria-hidden="true"></i>
            <div class="study-empty-title">${escapeHtml(title)}</div>
            <div class="study-empty-sub">${escapeHtml(subtitle)}</div>
        </div>
    `;
}

export function renderLoadingState(label = 'Loading study records...') {
    return `<div class="study-loading-row"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${escapeHtml(label)}</div>`;
}

let activeConfirmResolve = null;

export function confirmDestructive({
    title = 'Confirm Removal',
    message = 'Are you sure you want to delete this item? This action cannot be undone.',
    confirmLabel = 'Delete',
} = {}) {
    const modal = document.getElementById('study-confirm-modal');
    const titleEl = document.getElementById('confirm-modal-title');
    const msgEl = document.getElementById('confirm-modal-msg');
    const okBtn = document.getElementById('confirm-modal-ok');
    const cancelBtn = document.getElementById('confirm-modal-cancel');

    if (!modal || !okBtn || !cancelBtn) {
        return Promise.resolve(true);
    }

    if (activeConfirmResolve) {
        activeConfirmResolve(false);
        activeConfirmResolve = null;
    }

    if (titleEl) titleEl.textContent = title;
    if (msgEl) msgEl.textContent = message;
    okBtn.textContent = confirmLabel;
    modal.classList.remove('hidden');

    return new Promise((resolve) => {
        const settle = (result) => {
            modal.classList.add('hidden');
            okBtn.removeEventListener('click', onOk);
            cancelBtn.removeEventListener('click', onCancel);
            modal.removeEventListener('click', onBackdrop);
            document.removeEventListener('keydown', onKey);
            activeConfirmResolve = null;
            resolve(result);
        };
        const onOk = () => settle(true);
        const onCancel = () => settle(false);
        const onBackdrop = (ev) => {
            if (ev.target === modal) settle(false);
        };
        const onKey = (ev) => {
            if (ev.key === 'Escape') {
                ev.preventDefault();
                settle(false);
            }
        };
        activeConfirmResolve = settle;
        okBtn.addEventListener('click', onOk);
        cancelBtn.addEventListener('click', onCancel);
        modal.addEventListener('click', onBackdrop);
        document.addEventListener('keydown', onKey);
        cancelBtn.focus();
    });
}
