"""قفل المستند قبل تأكيده أو إلغائه: ضغطتان معاً، أو نافذة قديمة، لا تطبقان الأثر نفسه مرتين."""


def lock_status(document):
    """يقفل صف المستند ويقرأ حالته من قاعدة البيانات لا من الصفحة. يُستدعى داخل transaction قبل فحص الحالة."""
    document.status = type(document)._base_manager.select_for_update().values_list('status', flat=True).get(pk=document.pk)
