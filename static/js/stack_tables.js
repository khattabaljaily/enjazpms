/* اختبار خطاب KT-34: يضع لكل خلية في القوائم المكدّسة (.cx-table-wrap--stack) عنوان عمودها في data-label،
   فتظهر على الجوال بطاقةً مفهومة. يعمل عند التحميل وبعد كل رسم لجداول DataTables (الصفوف تأتي من الخادم). */
(function () {
    function label(table) {
        var heads = Array.prototype.map.call(table.querySelectorAll('thead th'), function (th) {
            return (th.innerText || th.textContent || '').trim();
        });
        Array.prototype.forEach.call(table.querySelectorAll('tbody tr'), function (tr) {
            Array.prototype.forEach.call(tr.children, function (td, i) {
                if (heads[i] && !td.hasAttribute('data-label')) td.setAttribute('data-label', heads[i]);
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
