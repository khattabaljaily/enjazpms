/* نافذة إرسال الفاتورة بواتساب: فتح محادثة العميل برسالة فيها الرابط، ومن الهاتف مشاركة ملف PDF نفسه. */
(function () {
    'use strict';
    const modal = document.getElementById('waModal');
    const openButton = document.getElementById('waOpenBtn');
    if (!modal || !openButton) return;

    const phone = document.getElementById('waPhone');
    const message = document.getElementById('waMessage');
    const errorBox = document.getElementById('waError');
    const send = document.getElementById('waSend');
    const share = document.getElementById('waShareFile');
    const touch = window.matchMedia('(pointer: coarse)').matches;
    let pdf = null;

    function showError(text) {
        errorBox.textContent = text || '';
        errorBox.hidden = !text;
    }
    function shareLabel(text) { share.querySelector('span').textContent = text; }
    function close() { modal.style.display = 'none'; openButton.focus(); }
    function csrf() {
        const match = document.cookie.match('(^|;) ?csrftoken=([^;]*)(;|$)');
        return match ? match[2] : '';
    }

    async function preparePdf() {
        if (!touch || !navigator.canShare) return;
        if (!navigator.canShare({ files: [new File(['x'], 'x.pdf', { type: 'application/pdf' })] })) return;
        share.hidden = false;
        share.disabled = true;
        shareLabel('جاري تجهيز الملف...');
        try {
            pdf = pdf || await EnjazPdf.fetch(modal.dataset.pdf);
            shareLabel('مشاركة ملف PDF');
            share.disabled = false;
        } catch (e) {
            share.hidden = true;    // يبقى الإرسال بالرابط متاحاً
        }
    }

    openButton.addEventListener('click', async function () {
        modal.style.display = 'flex';
        showError('');
        send.disabled = true;
        preparePdf();
        try {
            const response = await fetch(modal.dataset.url, { credentials: 'same-origin' });
            const data = await response.json();
            if (!data.success) throw new Error(data.message);
            if (!phone.value) phone.value = data.phone;
            phone.placeholder = data.dial_code ? '+' + data.dial_code + ' ...' : '';
            document.getElementById('waSaveHint').hidden = !data.will_save;
            message.value = data.message;
            send.disabled = false;
            if (!phone.value) phone.focus();
        } catch (e) {
            showError('تعذر تجهيز الرسالة، يرجى إغلاق النافذة والمحاولة مرة أخرى');
        }
    });

    send.addEventListener('click', async function () {
        showError('');
        if (!phone.value.trim()) { showError('اكتب رقم واتساب العميل'); phone.focus(); return; }
        const chat = window.open('', '_blank');     // قبل الطلب، كي لا يمنعها المتصفح
        send.disabled = true;
        try {
            const response = await fetch(modal.dataset.url, {
                method: 'POST', credentials: 'same-origin',
                headers: { 'X-CSRFToken': csrf(), 'Content-Type': 'application/json' },
                body: JSON.stringify({ phone: phone.value }),
            });
            const data = await response.json();
            if (!data.success) throw new Error(data.message);
            const url = 'https://wa.me/' + data.phone + '?text=' + encodeURIComponent(message.value);
            if (chat) { chat.opener = null; chat.location.replace(url); } else { window.location.href = url; }
            close();
        } catch (e) {
            if (chat) chat.close();
            showError(e instanceof TypeError || e instanceof SyntaxError ? 'تعذر الاتصال، يرجى المحاولة مرة أخرى' : e.message);
        } finally {
            send.disabled = false;
        }
    });

    share.addEventListener('click', async function () {
        if (!pdf) return;
        try {
            await navigator.share({ files: [pdf] });
            close();
        } catch (e) {
            if (e.name !== 'AbortError') showError('تعذرت مشاركة الملف، يمكن إرسال الرابط بدلاً منه');
        }
    });

    modal.addEventListener('click', function (event) {
        if (event.target === modal || event.target.closest('[data-wa-close]')) close();
    });
    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && modal.style.display !== 'none') close();
    });
})();
