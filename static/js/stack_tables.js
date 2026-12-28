/* اختبار خطاب KT-34: يضع لكل خلية في القوائم المكدّسة (.cx-table-wrap--stack) عنوان عمودها في data-label،
   فتظهر على الجوال بطاقةً مفهومة. يعمل عند التحميل وبعد كل رسم لجداول DataTables (الصفوف تأتي من الخادم). */
(function () {
    function label(table) {
        var heads = Array.prototype.map.call(table.querySelectorAll('thead th'), function (th) {
            return (th.innerText || th.textContent || '').trim();
        });
        Array.prototype.forEach.call(table.querySelectorAll('tbody tr'), function (tr) {
            Array.prototype.forEach.call(tr.children, function (td, i) {
                if (heads[i] && td.colSpan === 1 && !td.hasAttribute('data-label')) td.setAttribute('data-label', heads[i]);
            });
        });
    }
    function all() {
        document.querySelectorAll('.cx-table-wrap--stack table').forEach(label);
    }
    document.addEventListener('DOMContentLoaded', all);
    if (window.jQuery) {
        window.jQuery(document).on('draw.dt', function (e) { label(e.target); });
    }
    window.kTStackTables = all;
})();

/* تقارير الجوال: الجدول الأعرض من الشاشة (تقرير، بنود فاتورة، سجل سعر الصرف) كان يخفي أعمدة المبالغ خارجها.
   على الجوال فقط يصبح كل صف بطاقة: الاسم في سطر كامل، ثم كل رقم تحت عنوان عموده. الجدول الذي تسعه الشاشة يبقى جدولاً.
   التنسيق في components.css (.m-stack) محصور في الشاشة الصغيرة، فلا يمس الكمبيوتر ولا الطباعة. */
(function () {
    var TABLES = '.rpt-panel table, .doc-panel table.doc-table, .er-table-scroll table, .rd-panel table.rd-table, .cx-panel .table-responsive > table.table:not(.cx-table)';
    var KPIS = '.rpt-kpi-value';
    var small = window.matchMedia('(max-width: 576px)');

    function prepare(table) {
        var heads = [];
        table.querySelectorAll('thead tr:last-child th').forEach(function (th) {
            for (var i = 0; i < (th.colSpan || 1); i++) heads.push(th.textContent.replace(/\s+/g, ' ').trim());
        });
        table.querySelectorAll('tbody tr, tfoot tr').forEach(function (tr) {
            var col = 0, titled = false;
            Array.prototype.forEach.call(tr.children, function (td) {
                var head = heads[col] || '';
                col += td.colSpan || 1;
                if (head === '#' || head === 'م') { if (td.colSpan === 1) { td.classList.add('m-num'); return; } }
                if (!titled) { titled = true; td.classList.add('m-title'); return; }
                if (!td.textContent.trim() && !td.children.length) td.classList.add('m-empty');
                else if (head && !td.hasAttribute('data-label')) td.setAttribute('data-label', head);
            });
        });
        table.setAttribute('data-m-ready', '1');
    }

    function run() {
        document.querySelectorAll(TABLES).forEach(function (table) {
            table.classList.remove('m-stack');
            var wrap = table.parentElement;
            if (!small.matches || !table.tHead || !wrap || table.offsetWidth <= wrap.clientWidth + 1) return;
            if (!table.hasAttribute('data-m-ready')) prepare(table);
            table.classList.add('m-stack');
        });
        /* رقم مؤشر أطول من بطاقته: يصغر حتى يظهر كاملاً بدل أن يُقص */
        document.querySelectorAll(KPIS).forEach(function (el) {
            el.style.fontSize = '';
            if (!window.matchMedia('(max-width: 992px)').matches) return;
            var size = parseFloat(getComputedStyle(el).fontSize);
            while (el.scrollWidth > el.clientWidth + 1 && size > 12) { size -= 1; el.style.fontSize = size + 'px'; }
        });
    }

    var timer, width = window.innerWidth;
    document.addEventListener('DOMContentLoaded', run);
    window.addEventListener('load', run);
    window.addEventListener('resize', function () {
        if (window.innerWidth === width) return;
        width = window.innerWidth; clearTimeout(timer); timer = setTimeout(run, 150);
    });
    window.mobileTables = run;
})();
