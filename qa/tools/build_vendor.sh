#!/bin/bash
# يبني static/vendor من حزم npm المتحقق من بصمتها في /tmp/kt_vendor_x (KT-33/KT-35)
set -e
P=$1; X=/tmp/kt_vendor_x; V=$P/static/vendor
rm -rf $V; mkdir -p $V/bootstrap-5.3.0 $V/datatables-1.13.6 $V/chartjs-4.4.0 $V/fontawesome-6.4.0/css $V/fontawesome-6.4.0/webfonts $V/fonts $V/licenses
cp $X/bootstrap-5.3.0/dist/css/bootstrap.rtl.min.css{,.map} $V/bootstrap-5.3.0/
cp $X/bootstrap-5.3.0/dist/js/bootstrap.bundle.min.js{,.map} $V/bootstrap-5.3.0/
cp $X/jquery-3.7.1/dist/jquery.min.js $V/jquery-3.7.1.min.js
cp $X/datatables.net-1.13.6/js/jquery.dataTables.min.js $V/datatables-1.13.6/
cp $X/datatables.net-bs5-1.13.6/js/dataTables.bootstrap5.min.js $X/datatables.net-bs5-1.13.6/css/dataTables.bootstrap5.min.css $V/datatables-1.13.6/
cp $X/chart.js-4.4.0/dist/chart.umd.js $V/chartjs-4.4.0/chart.umd.min.js
cp $X/chart.js-4.4.0/dist/chart.umd.js.map $V/chartjs-4.4.0/
cp $X/fortawesome-fontawesome-free-6.4.0/css/all.min.css $V/fontawesome-6.4.0/css/
cp $X/fortawesome-fontawesome-free-6.4.0/webfonts/*.woff2 $X/fortawesome-fontawesome-free-6.4.0/webfonts/*.ttf $V/fontawesome-6.4.0/webfonts/
cp $X/bootstrap-5.3.0/LICENSE $V/licenses/bootstrap.txt
cp $X/jquery-3.7.1/LICENSE.txt $V/licenses/jquery.txt
cp $X/datatables.net-1.13.6/License.txt $V/licenses/datatables.txt 2>/dev/null || cp $X/datatables.net-1.13.6/LICENSE* $V/licenses/datatables.txt
cp $X/chart.js-4.4.0/LICENSE.md $V/licenses/chartjs.md
cp $X/fortawesome-fontawesome-free-6.4.0/LICENSE.txt $V/licenses/fontawesome.txt
cat > $V/fonts/cairo.css <<'CSS'
/* خط Cairo من ملفات المشروع نفسه (static/fonts/cairo) بدل Google Fonts — يعمل بلا إنترنت (KT-33) */
@font-face{font-family:'Cairo';font-weight:200;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-ExtraLight.ttf') format('truetype')}
@font-face{font-family:'Cairo';font-weight:300;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-Light.ttf') format('truetype')}
@font-face{font-family:'Cairo';font-weight:400;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-Regular.ttf') format('truetype')}
@font-face{font-family:'Cairo';font-weight:500;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-Medium.ttf') format('truetype')}
@font-face{font-family:'Cairo';font-weight:600;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-SemiBold.ttf') format('truetype')}
@font-face{font-family:'Cairo';font-weight:700;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-Bold.ttf') format('truetype')}
@font-face{font-family:'Cairo';font-weight:800;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-ExtraBold.ttf') format('truetype')}
@font-face{font-family:'Cairo';font-weight:900;font-style:normal;font-display:swap;src:url('../../fonts/cairo/Cairo-Black.ttf') format('truetype')}
CSS
if [ "$2" = "ruqaa" ]; then
  mkdir -p $V/fonts/aref-ruqaa
  for w in 400 700; do for s in arabic latin; do cp $X/fontsource-aref-ruqaa-5.3.0/files/aref-ruqaa-$s-$w-normal.woff2 $V/fonts/aref-ruqaa/; done; done
  cp $X/fontsource-aref-ruqaa-5.3.0/LICENSE $V/licenses/aref-ruqaa.txt
  {
  echo "/* خط Aref Ruqaa محلياً (fontsource 5.3.0) بدل Google Fonts (KT-35) */"
  for w in 400 700; do
    echo "@font-face{font-family:'Aref Ruqaa';font-weight:$w;font-style:normal;font-display:swap;src:url('aref-ruqaa/aref-ruqaa-arabic-$w-normal.woff2') format('woff2');unicode-range:U+0600-06FF,U+0750-077F,U+0870-088E,U+0890-0891,U+0897-08E1,U+08E3-08FF,U+200C-200E,U+2010-2011,U+204F,U+2E41,U+FB50-FDFF,U+FE70-FE74,U+FE76-FEFC,U+102E0-102FB,U+10E60-10E7E,U+10EC2-10EC4,U+10EFC-10EFF,U+1EE00-1EEFF}"
    echo "@font-face{font-family:'Aref Ruqaa';font-weight:$w;font-style:normal;font-display:swap;src:url('aref-ruqaa/aref-ruqaa-latin-$w-normal.woff2') format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}"
  done
  } > $V/fonts/aref-ruqaa.css
fi
cat > $V/README.md <<'MD'
# مكتبات الواجهة محلياً (اختبار إنجاز الشامل KT-33/KT-35)
كانت تُحمَّل من cdn.jsdelivr.net وcode.jquery.com وcdn.datatables.net وcdnjs.cloudflare.com وGoogle Fonts،
فينكسر النظام كله إن غاب الإنترنت أو حُجبت تلك النطاقات. الإصدارات نفسها، من سجل npm، وتحققتُ من بصمة كل حزمة
(sha512 من `dist.integrity`) قبل النسخ:

| المكتبة | الإصدار | الحزمة |
|---|---|---|
| Bootstrap (RTL) | 5.3.0 | bootstrap |
| jQuery | 3.7.1 | jquery |
| DataTables + Bootstrap 5 | 1.13.6 | datatables.net, datatables.net-bs5 |
| Chart.js | 4.4.0 | chart.js (`dist/chart.umd.js`، مصغّر أصلاً) |
| Font Awesome Free | 6.4.0 | @fortawesome/fontawesome-free |
| Cairo | ملفات المشروع `static/fonts/cairo` | — |
MD
echo built $V; du -sh $V
