/* اختبار خطاب KT-38: حقول كثيرة لها عنوان مرئي غير مربوط بها برمجياً (label بلا for، أو حقل بلا id)، أو بلا عنوان
   أصلاً (بحث وفلاتر)، فلا يعلن قارئ الشاشة اسمها. هذا السكربت يعطي كل حقل مرئي بلا اسم برمجي اسماً، بالترتيب:
   1) عنوان مرئي (label) في حاويته القريبة يُربط به بـfor/id؛ 2) نصه الإرشادي (placeholder)؛
   3) للقائمة: أول خيار فيها («كل الحالات»...)؛ 4) داخل جدول: رأس عموده. ويعمل على الحقول التي تُضاف لاحقاً. */
(function () {
    var SELECTOR = 'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]), select, textarea';
    var seq = 0;

    function hasName(el) {
        if (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.title) return true;
        if (el.closest('label')) return true;
        return !!(el.id && document.querySelector('label[for="' + CSS.escape(el.id) + '"]'));
    }

    function text(node) { return (node && (node.innerText || node.textContent) || '').replace(/\s+/g, ' ').trim(); }

    function nearbyLabel(el) {
        var box = el.parentElement;
        for (var depth = 0; box && depth < 3; depth++, box = box.parentElement) {
            var labels = box.querySelectorAll('label:not([for])');
            var controls = box.querySelectorAll(SELECTOR);
            if (labels.length === 1 && controls.length === 1) return labels[0];
            if (controls.length > 1) return null;
        }
        return null;
    }

    function columnHeader(el) {
        var cell = el.closest('td, th');
        var table = el.closest('table');
        if (!cell || !table) return '';
        var idx = Array.prototype.indexOf.call(cell.parentElement.children, cell);
        var head = table.querySelectorAll('thead th')[idx];
        return text(head);
    }

    function name(el) {
        if (hasName(el)) return;
        var lab = nearbyLabel(el);
        if (lab && text(lab)) {
            if (!el.id) el.id = 'kt-field-' + (++seq);
            lab.htmlFor = el.id;
            return;
        }
        var guess = el.getAttribute('placeholder') || columnHeader(el)
            || (el.tagName === 'SELECT' && el.options.length ? text(el.options[0]) : '');
        if (guess) el.setAttribute('aria-label', guess);
    }

    function run(root) {
        (root || document).querySelectorAll(SELECTOR).forEach(name);
    }

    document.addEventListener('DOMContentLoaded', function () {
        run(document);
        var pending = null;
        new MutationObserver(function () {
            if (pending) return;
            pending = setTimeout(function () { pending = null; run(document); }, 150);
        }).observe(document.body, {childList: true, subtree: true});
    });
})();
