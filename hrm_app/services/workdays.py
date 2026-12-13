"""Utilitas hari kerja pabrik (Senin–Jumat) untuk prorata gaji, cuti, dan kalender absensi.

Hari libur nasional belum dimasukkan (keterbatasan mockup, lihat README).
"""
import calendar
from datetime import date, timedelta


def parse_date(value: str) -> date:
    """Mengubah string YYYY-MM-DD menjadi objek date (ValueError bila format salah)."""
    return date.fromisoformat(str(value).strip()[:10])


def period_bounds(period: str) -> tuple[date, date]:
    """Tanggal pertama dan terakhir untuk periode YYYY-MM."""
    year, month = (int(x) for x in period.split("-"))
    last = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last)


def working_days(start: date, end: date) -> list[date]:
    """Daftar hari kerja Senin–Jumat dari start sampai end (inklusif)."""
    days: list[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def count_working_days(start: date, end: date) -> int:
    return len(working_days(start, end)) if start <= end else 0
