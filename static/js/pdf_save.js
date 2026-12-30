/* زر «حفظ PDF»: <button data-pdf-url="..."> يجلب الملف من السيرفر ويحفظه باسمه.
   data-pdf-url="self" = الصفحة المفتوحة نفسها بفلاترها، وdata-pdf-search="#id" يضيف كلمة البحث المكتوبة. */
(function () {
    'use strict';

    function fileName(response) {
        const header = response.headers.get('Content-Disposition') || '';
        const match = header.match(/filename\*=UTF-8''([^;]+)/i);
        return match ? decodeURIComponent(match[1]) : 'document.pdf';
    }

    function pageUrl(search) {
        const url = new URL(window.location.href);
        url.hash = '';
        url.searchParams.set('_pdf', '1');
        if (search) url.searchParams.set('q', search);
        return url.href;
    }

    async function fetchPdf(url, search) {
        if (url === 'self') url = pageUrl(search);
        const response = await fetch(url, { credentials: 'same-origin' });
        const type = response.headers.get('Content-Type') || '';
        if (!response.ok || !type.includes('application/pdf')) {
            const data = type.includes('json') ? await response.json() : {};
            throw new Error(data.message || 'تعذر حفظ الملف، يرجى المحاولة مرة أخرى');
        }
        return new File([await response.blob()], fileName(response), { type: 'application/pdf' });
    }

    function saveFile(file) {
        const link = document.createElement('a');
        link.href = URL.createObjectURL(file);
        link.download = file.name;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(function () { URL.revokeObjectURL(link.href); }, 60000);
    }

    window.EnjazPdf = { fetch: fetchPdf, save: saveFile };

    document.addEventListener('click', async function (event) {
        const button = event.target.closest('[data-pdf-url]');
        if (!button || button.disabled) return;
        const original = button.innerHTML;
        button.disabled = true;
        button.innerHTML = '<i class="fas fa-spinner fa-spin"></i>' + (original.includes('حفظ') ? '<span> جاري التجهيز...</span>' : '');
        try {
            const box = button.dataset.pdfSearch && document.querySelector(button.dataset.pdfSearch);
            saveFile(await fetchPdf(button.dataset.pdfUrl, box ? box.value.trim() : ''));
        } catch (error) {
            const message = error instanceof TypeError ? 'تعذر الاتصال، يرجى المحاولة مرة أخرى' : error.message;
            if (window.Enjaz && Enjaz.toast) Enjaz.toast(message, 'error'); else window.alert(message);
        } finally {
            button.disabled = false;
            button.innerHTML = original;
        }
    });
})();
