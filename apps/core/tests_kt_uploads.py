"""
اختبار خطاب 2026-12-05 — رفع الصور (الركن 3.6): HTML وSVG بسكربت وملف متنكر يُرفض، والصورة الحقيقية تُقبل
بعد إعادة معالجتها (بلا بيانات الموقع) وباسم يولّده النظام. فشل قبل الإصلاح على مسار الكتالوج.
"""
import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from PIL import Image

from apps.core.uploads import clean_image_upload


def png_bytes(size=(8, 8)):
    out = io.BytesIO()
    Image.new('RGB', size, (200, 30, 30)).save(out, 'PNG')
    return out.getvalue()


def jpeg_with_gps():
    img = Image.new('RGB', (8, 8), (10, 120, 200))
    exif = Image.Exif()
    exif[0x8825] = {1: 'N', 2: (15.0, 36.0, 0.0), 3: 'E', 4: (32.0, 32.0, 0.0)}   # IFD GPS
    exif[0x010F] = 'KT camera'
    out = io.BytesIO()
    img.save(out, 'JPEG', exif=exif)
    return out.getvalue()


def upload(name, content, ctype='image/png'):
    return SimpleUploadedFile(name, content, content_type=ctype)


class CleanImageUploadTests(SimpleTestCase):
    def test_hostile_files_refused_whatever_their_name_or_header(self):
        hostile = {
            'html-as-jpg': upload('photo.jpg', b'<html><script>alert(1)</script></html>', 'image/jpeg'),
            'svg-script': upload('logo.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', 'image/svg+xml'),
            'html': upload('page.html', b'<script>alert(1)</script>', 'text/html'),
            'text-as-png': upload('x.png', b'not an image at all', 'image/png'),
            'empty': upload('e.png', b'', 'image/png'),
        }
        for label, f in hostile.items():
            with self.assertRaises(ValueError, msg=label) as ctx:
                clean_image_upload(f)
            self.assertNotIn('Traceback', str(ctx.exception))

    def test_polyglot_png_plus_html_is_reencoded_without_the_html(self):
        poly = upload('x.html', png_bytes() + b'<script>alert(1)</script>')
        out = clean_image_upload(poly)
        self.assertTrue(out.name.endswith('.png'), 'الامتداد يحدده النظام لا العميل')
        self.assertNotIn(b'<script', out.read())

    def test_real_image_accepted_with_generated_name(self):
        out = clean_image_upload(upload('صورة الدواء.PNG', png_bytes()))
        self.assertRegex(out.name, r'^[0-9a-f]{32}\.png$')
        Image.open(io.BytesIO(out.read())).verify()

    def test_gps_and_exif_are_stripped(self):
        out = clean_image_upload(upload('cam.jpg', jpeg_with_gps(), 'image/jpeg'))
        reread = Image.open(io.BytesIO(out.read()))
        self.assertEqual(len(reread.getexif()), 0, 'لا بيانات وصفية بعد المعالجة')

    def test_size_limit(self):
        with self.assertRaises(ValueError):
            clean_image_upload(upload('big.png', png_bytes()), max_bytes=10)

    def test_ico_only_when_allowed(self):
        out = io.BytesIO()
        Image.new('RGB', (16, 16), (1, 2, 3)).save(out, 'ICO')
        with self.assertRaises(ValueError):
            clean_image_upload(upload('f.ico', out.getvalue(), 'image/x-icon'))
        self.assertTrue(clean_image_upload(upload('f.ico', out.getvalue(), 'image/x-icon'), allow_ico=True).name.endswith('.ico'))


# ── اختبارات المسارات نفسها (فشلت قبل الإصلاح: الكتالوج حفظ HTML كما هو، والشعار قبل SVG بسكربت) ──
import shutil
import tempfile

from django.test import override_settings
from django.urls import reverse

from apps.core.test_utils import TenantTestCase

HOSTILE = (
    ('photo.jpg', b'<html><script>alert(1)</script></html>', 'image/jpeg'),
    ('logo.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', 'image/svg+xml'),
    ('page.html', b'<script>alert(1)</script>', 'text/html'),
)


class UploadEndpointTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp(prefix='kt_media_')
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)
        super().tearDown()

    def stored_files(self):
        import os
        found = []
        for root, _dirs, files in os.walk(self.media):
            found += [os.path.join(root, f) for f in files]
        return found

    def test_catalog_item_create_refuses_hostile_files_and_accepts_real_image(self):
        from apps.catalog.models import MasterDrug
        from apps.items.models import Item
        drug = MasterDrug.objects.create(generic_name='Paracetamol KT', dosage_form='Tablet', strength='500mg')
        url = reverse('items:item_create_from_catalog')
        for i, (name, content, ctype) in enumerate(HOSTILE):
            resp = self.client.post(url, {'master_drug_id': drug.pk, 'name': f'صنف عدائي {i}',
                                          'image': upload(name, content, ctype)})
            self.assertEqual(resp.status_code, 400, (name, resp.content[:200]))
            self.assertFalse(Item.objects.filter(tenant=self.tenant, name=f'صنف عدائي {i}').exists(), name)
        self.assertEqual(self.stored_files(), [], 'لا ملف عدائي يُحفظ على القرص')
        resp = self.client.post(url, {'master_drug_id': drug.pk, 'name': 'صنف بصورة حقيقية',
                                      'image': upload('real.png', png_bytes())})
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        item = Item.objects.get(tenant=self.tenant, name='صنف بصورة حقيقية')
        self.assertTrue(item.image.name.endswith(('.png', '.jpg', '.jpeg', '.webp')), item.image.name)

    def test_tenant_logo_refuses_svg_and_html(self):
        url = reverse('core:tenant_logo_upload_api')
        for name, content, ctype in HOSTILE:
            resp = self.client.post(url, {'logo': upload(name, content, ctype)})
            self.assertEqual(resp.status_code, 400, (name, resp.content[:200]))
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.logo)
        resp = self.client.post(url, {'logo': upload('logo.png', png_bytes())})
        self.assertEqual(resp.status_code, 200, resp.content[:200])

    def test_store_cover_refuses_hostile_file(self):
        from apps.store.models import StoreSettings
        url = reverse('store:manage_settings')
        self.client.post(url, {'display_name': 'متجر', 'cover_image': upload(*HOSTILE[0])})
        store = StoreSettings.objects.filter(tenant=self.tenant).first()
        self.assertTrue(store is None or not store.cover_image, store and store.cover_image.name)
        self.assertEqual(self.stored_files(), [])
