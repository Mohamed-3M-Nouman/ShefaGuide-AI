"""Canonical Egyptian governorates used for profile and aggregate metrics."""

EGYPT_GOVERNORATES = frozenset(
    {
        "القاهرة",
        "الجيزة",
        "الإسكندرية",
        "الدقهلية",
        "الشرقية",
        "القليوبية",
        "المنوفية",
        "الغربية",
        "البحيرة",
        "كفر الشيخ",
        "دمياط",
        "بورسعيد",
        "الإسماعيلية",
        "السويس",
        "شمال سيناء",
        "جنوب سيناء",
        "بني سويف",
        "الفيوم",
        "أسيوط",
        "الوادي الجديد",
        "سوهاج",
        "قنا",
        "الأقصر",
        "أسوان",
        "البحر الأحمر",
        "مطروح",
        "المنيا",
        "أخرى",
    }
)


def normalize_governorate(value: object) -> str | None:
    """Return a canonical governorate only when it is on the application's allowlist."""
    candidate = str(value or "").strip()
    return candidate if candidate in EGYPT_GOVERNORATES else None
